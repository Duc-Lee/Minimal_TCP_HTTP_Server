"""Multi-round concurrent TCP/HTTP transfer stress test with mbuf zero-leak verification."""

from __future__ import annotations

import os
import subprocess
import sys
import time

from tests.common.http import run_memaudit
from tests.common.qemu import (
    LARGEFILE_SIZE,
    QemuSession,
    README_PATH,
    get_rst_port,
    make_arg_parser,
)


def run_round(host: str, port: int, conns: int, timeout: int, readme_size: int) -> int:
    procs: list[tuple[subprocess.Popen[str], str, int]] = []
    for idx in range(conns):
        if idx % 2 == 0:
            path, expected_size = "largefile.bin", LARGEFILE_SIZE
        else:
            path, expected_size = "README", readme_size
        proc = subprocess.Popen(
            [
                "curl", "-s", "--noproxy", "*",
                "-o", os.devnull, "-m", str(timeout),
                "-w", "%{http_code} %{size_download} %{time_total}",
                f"http://{host}:{port}/{path}",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        procs.append((proc, path, expected_size))

    passed = 0
    for idx, (proc, path, expected_size) in enumerate(procs):
        stdout, _ = proc.communicate()
        curl_out = (stdout or "").strip()
        fields = curl_out.split()
        matched = len(fields) >= 2 and fields[0] == "200" and fields[1] == str(expected_size)
        passed += int(matched)
        print(f"    conn {idx + 1} /{path} -> {curl_out or 'timeout'} ({'ok' if matched else 'fail'})")
    return passed


def main() -> int:
    parser = make_arg_parser("Concurrent TCP/HTTP stress & mbuf pool integrity test")
    parser.add_argument("--conns", type=int, default=5, help="Parallel connections per round")
    parser.add_argument("--rounds", type=int, default=3, help="Number of rounds")
    parser.add_argument("--loss", type=int, default=0, help="Simulated packet loss percentage")
    parser.add_argument("--timeout", type=int, default=60, help="Per-connection curl timeout (s)")
    args = parser.parse_args()
    rst_port = get_rst_port(args)

    readme_size = README_PATH.stat().st_size
    total = args.conns * args.rounds

    with QemuSession(port=args.port, rst_port=rst_port, boot_cmd="httpd &\n") as qemu:
        if args.loss > 0:
            qemu.run_cmd(f"setloss {args.loss}", until=r"set loss rate", timeout=5.0)

        passed = 0
        started = time.monotonic()
        for round_no in range(1, args.rounds + 1):
            print(f"  round {round_no}/{args.rounds}: {args.conns} parallel conns (loss={args.loss}%)")
            passed += run_round(args.host, args.port, args.conns, args.timeout, readme_size)
        elapsed = time.monotonic() - started

        assert passed == total, f"concurrent transfers incomplete: {passed}/{total}"

        if args.loss > 0:
            qemu.run_cmd("setloss 0", until=r"set loss rate", timeout=5.0)

        audit_ok, parsed, raw = run_memaudit(qemu, wait_sec=25, flush=True)
        assert audit_ok, f"memaudit failed after concurrent stress ({parsed}):\n{raw}"
        qemu.assert_clean_console()

    pool = parsed.get("pool", ("512", "?", "?"))
    print(f"  summary: {passed}/{total} ok in {elapsed:.2f}s | mbuf free={pool[1]}/{pool[0]} | leaked=0 zombie=0")
    print("PASS: tcp/test_concurrency")
    return 0


if __name__ == "__main__":
    sys.exit(main())
