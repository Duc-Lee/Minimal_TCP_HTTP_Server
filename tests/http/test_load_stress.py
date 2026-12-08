"""High-concurrency HTTP load test (200 reqs @ 50 concurrency), zero-leak audit & sendfile CPU savings."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import re
import socket
import sys
import time

from tests.common.http import http_get, read_http_response, run_memaudit, sha256_bytes, sha256_file
from tests.common.qemu import (
    LARGEFILE_PATH,
    LARGEFILE_SIZE,
    QemuSession,
    README_PATH,
    get_rst_port,
    make_arg_parser,
)


def test_concurrent_burst(host: str, port: int, total_reqs: int = 200, concurrency: int = 50) -> None:
    print(f"  concurrent_{concurrency} ({total_reqs} reqs):", end=" ", flush=True)
    request = f"GET /README HTTP/1.0\r\nHost: {host}\r\n\r\n".encode()
    readme_size = README_PATH.stat().st_size

    def send_request(_: int) -> bool:
        for _attempt in range(2):
            try:
                with socket.create_connection((host, port), timeout=30.0) as sock:
                    sock.settimeout(30.0)
                    sock.sendall(request)
                    headers, body = read_http_response(sock)
                if "200 OK" in headers and len(body) == readme_size:
                    return True
            except OSError:
                pass
        return False

    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        results = list(pool.map(send_request, range(total_reqs)))
    elapsed = time.monotonic() - started

    passed = sum(results)
    assert passed == total_reqs, f"only {passed}/{total_reqs} succeeded"
    print(f"ok ({passed}/{total_reqs} in {elapsed:.2f}s)")


def bench_httpd_cycles(host: str, port: int, flags: str, expected_sha: str) -> float:
    with QemuSession(port=port, rst_port=port + 1, boot_cmd=f"httpd {flags} &\n") as qemu:
        # Warm up ARP cache before benchmarking
        http_get(host, port, "/README", version="1.1", timeout=15.0)
        time.sleep(0.15)
        pos = qemu.log_pos()

        for _ in range(2):
            headers, body = http_get(
                host,
                port,
                "/largefile.bin",
                version="1.1",
                expected_bytes=LARGEFILE_SIZE,
                timeout=20.0,
            )
            assert "200 OK" in headers and len(body) == LARGEFILE_SIZE
            assert sha256_bytes(body) == expected_sha
            time.sleep(0.15)

        qemu.assert_clean_console()
        bench_log = qemu.read_log()[pos:]

    samples = [int(x) for x in re.findall(r"\[bench\].*file=largefile\.bin.*cycles=(\d+)", bench_log)]
    assert samples, f"no [bench] cycle logs found:\n{bench_log[-500:]}"
    return sum(samples) / len(samples)


def test_sendfile_cpu_savings(host: str, base_port: int) -> None:
    print("  sendfile_cpu_savings (rdcycle):", end=" ", flush=True)
    expected_sha = sha256_file(LARGEFILE_PATH)

    rw_cycles = bench_httpd_cycles(host, base_port + 20, "-r -b", expected_sha)
    sf_cycles = bench_httpd_cycles(host, base_port + 22, "-b", expected_sha)
    saved_pct = (rw_cycles - sf_cycles) * 100.0 / rw_cycles
    assert sf_cycles < rw_cycles and saved_pct >= 25.0, (
        f"insufficient CPU savings: {saved_pct:.1f}% (rw={rw_cycles:.0f}, sf={sf_cycles:.0f})"
    )
    print(f"ok (saved {saved_pct:.1f}%: {rw_cycles / 1e6:.1f}M -> {sf_cycles / 1e6:.1f}M cycles)")


def main() -> int:
    parser = make_arg_parser("HTTP high-concurrency burst, zero-leak audit & sendfile CPU benchmark")
    parser.add_argument("--reqs", type=int, default=200, help="Total requests in burst test")
    parser.add_argument("--concurrency", type=int, default=50, help="Concurrent worker threads")
    args = parser.parse_args()
    rst_port = get_rst_port(args)

    with QemuSession(port=args.port, rst_port=rst_port, boot_cmd="httpd &\n") as qemu:
        test_concurrent_burst(args.host, args.port, total_reqs=args.reqs, concurrency=args.concurrency)

        print("  memaudit_after_burst:", end=" ", flush=True)
        ok, parsed, raw = run_memaudit(qemu, wait_sec=25, flush=True)
        assert ok, f"memaudit failed after burst ({parsed}):\n{raw}"
        print("ok (leaked=0, zombie=0)")
        qemu.assert_clean_console()

    test_sendfile_cpu_savings(args.host, args.port)
    print("PASS: http/test_load_stress")
    return 0


if __name__ == "__main__":
    sys.exit(main())
