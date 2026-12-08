"""TCP kernel edge-case selftest, garbage/RST handling, mid-stream abort & 2MSL TIME_WAIT reclaim."""

from __future__ import annotations

import re
import socket
import struct
import sys
import time

from tests.common.http import http_get, read_http_response, run_memaudit
from tests.common.qemu import (
    QemuSession,
    README_PATH,
    get_rst_port,
    make_arg_parser,
)


def test_kernel_edge_selftest(qemu: QemuSession) -> None:
    print("  kernel_edge_selftest (netstat -t):", end=" ", flush=True)
    output = qemu.run_cmd("netstat -t", until=r"netstat -t: (PASS|FAIL)", timeout=10.0)
    match = re.search(r"netstat -t: (PASS|FAIL)", output)
    assert match and match.group(1) == "PASS" and "tcp_edge_selftest: PASS" in output, output
    print("ok")


def test_garbage_and_closed_port(host: str, port: int, rst_port: int) -> None:
    print("  garbage_and_closed_port:", end=" ", flush=True)
    started = time.monotonic()
    rst_ok = False
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(1.0)
    try:
        sock.connect((host, rst_port))
        sock.sendall(b"GARBAGE\r\n")
        if sock.recv(64) == b"":
            rst_ok = True
    except (ConnectionRefusedError, ConnectionResetError, BrokenPipeError, OSError):
        rst_ok = True
    finally:
        sock.close()
    elapsed_ms = (time.monotonic() - started) * 1000.0
    assert rst_ok and elapsed_ms < 200.0, f"closed port RST failed (ok={rst_ok}, dt={elapsed_ms:.1f}ms)"

    bad_payloads = [
        b"\x00\xff\xfe\x01" * 32,
        b"BADMETHOD /\r\n\r\n",
        b"GET /../../etc/passwd HTTP/1.1\r\nHost: x\r\n\r\n",
    ]
    for payload in bad_payloads:
        conn = socket.create_connection((host, port), timeout=3.0)
        try:
            conn.sendall(payload)
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        finally:
            conn.close()
        time.sleep(0.05)

    headers, body = http_get(host, port, "/README", version="1.1", timeout=5.0)
    assert "200 OK" in headers and len(body) == README_PATH.stat().st_size
    print(f"ok (rst={elapsed_ms:.1f}ms)")


def test_half_close(host: str, port: int) -> None:
    print("  half_close:", end=" ", flush=True)
    with socket.create_connection((host, port), timeout=5.0) as sock:
        sock.settimeout(5.0)
        sock.sendall(b"GET /README HTTP/1.0\r\n\r\n")
        sock.shutdown(socket.SHUT_WR)
        headers, body = read_http_response(sock)
    assert "200 OK" in headers and len(body) == README_PATH.stat().st_size
    print("ok")


def test_client_abort_mid_stream(qemu: QemuSession, host: str, port: int) -> None:
    print("  client_abort_mid_stream (loss 10%, SO_LINGER RST):", end=" ", flush=True)
    qemu.run_cmd("setloss 10", until=r"set loss rate", timeout=5.0)

    for _ in range(3):
        sock = socket.create_connection((host, port), timeout=5.0)
        try:
            sock.sendall(b"GET /largefile.bin HTTP/1.0\r\n\r\n")
            sock.recv(16384)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        finally:
            sock.close()
        time.sleep(0.2)

    qemu.run_cmd("setloss 0", until=r"set loss rate", timeout=5.0)
    ok, parsed, raw = run_memaudit(qemu, wait_sec=10, flush=False)
    assert ok, f"abort memaudit failed ({parsed}):\n{raw}"
    print("ok (leaked=0, zombie=0)")


def test_time_wait_burst_and_2msl_reclaim(qemu: QemuSession, host: str, port: int) -> None:
    print("  time_wait_burst_and_2msl (40 conns > 32 PCB):", end=" ", flush=True)
    readme_size = README_PATH.stat().st_size

    for i in range(40):
        headers, body = http_get(host, port, "/README", version="1.0", timeout=5.0)
        assert "200 OK" in headers and len(body) == readme_size, f"burst conn {i} failed"

    burst_audit = qemu.run_cmd("memaudit", until=r"memaudit: (PASS|FAIL)", timeout=8.0)
    tw_match = re.search(
        r"tcp\s+:\s+pcb_free=\d+/32\s+listen=1\s+conns=(\d+)\s+time_wait=(\d+)\s+zombie=0",
        burst_audit,
    )
    assert tw_match, f"post-burst memaudit failed:\n{burst_audit}"
    tw_count = int(tw_match.group(2))
    assert tw_count > 0, f"expected TIME_WAIT PCBs after burst, got:\n{burst_audit}"

    # Wait past 2*MSL (200 ticks = 20s at 10 Hz) and verify full reclaim
    time.sleep(21.5)
    ok, parsed, final_audit = run_memaudit(qemu, wait_sec=5, flush=True)
    assert ok, f"2MSL memaudit failed ({parsed}):\n{final_audit}"
    assert re.search(
        r"tcp\s+:\s+pcb_free=31/32\s+listen=1\s+conns=0\s+time_wait=0\s+zombie=0",
        final_audit,
    ), f"2MSL reclaim incomplete:\n{final_audit}"
    print(f"ok (tw_burst={tw_count} -> tw=0, pcb_free=31/32)")


def main() -> int:
    args = make_arg_parser("TCP edge cases, abort recovery & TIME_WAIT 2MSL reclaim").parse_args()
    rst_port = get_rst_port(args)

    with QemuSession(port=args.port, rst_port=rst_port, boot_cmd="httpd &\n") as qemu:
        test_kernel_edge_selftest(qemu)
        test_garbage_and_closed_port(args.host, args.port, rst_port)
        test_half_close(args.host, args.port)
        test_client_abort_mid_stream(qemu, args.host, args.port)
        test_time_wait_burst_and_2msl_reclaim(qemu, args.host, args.port)
        qemu.assert_clean_console()

    print("PASS: tcp/test_edge_and_2msl")
    return 0


if __name__ == "__main__":
    sys.exit(main())
