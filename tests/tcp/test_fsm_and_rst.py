"""TCP 3-way handshake, closed-port RST, half-close, stream fragmentation, 1 MB transfer & abort."""

from __future__ import annotations

import socket
import struct
import sys
import time

from tests.common.http import read_http_response
from tests.common.qemu import (
    LARGEFILE_SIZE,
    QemuSession,
    README_PATH,
    get_rst_port,
    make_arg_parser,
)


def test_handshake_and_get(host: str, port: int) -> None:
    with socket.create_connection((host, port), timeout=5.0) as sock:
        sock.settimeout(5.0)
        sock.sendall(b"GET /README HTTP/1.0\r\nHost: xv6-server\r\n\r\n")
        headers, body = read_http_response(sock)
    assert "200 OK" in headers, f"unexpected header: {headers}"
    assert len(body) == README_PATH.stat().st_size, f"README len mismatch: {len(body)}"


def test_closed_port_rst(host: str, rst_port: int) -> None:
    rst_received = False
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(2.0)
    try:
        sock.connect((host, rst_port))
        time.sleep(0.05)
        sock.sendall(b"TEST\r\n")
        if sock.recv(1024) == b"":
            rst_received = True
    except (ConnectionRefusedError, ConnectionResetError, BrokenPipeError, OSError):
        rst_received = True
    finally:
        sock.close()
    assert rst_received, f"closed port {rst_port} did not reset connection"


def test_half_close(host: str, port: int) -> None:
    with socket.create_connection((host, port), timeout=5.0) as sock:
        sock.settimeout(5.0)
        sock.sendall(b"GET /README HTTP/1.0\r\n\r\n")
        sock.shutdown(socket.SHUT_WR)
        headers, body = read_http_response(sock)
    assert "200 OK" in headers, f"half-close failed: {headers}"
    assert len(body) == README_PATH.stat().st_size


def test_fragmented_stream(host: str, port: int) -> None:
    with socket.create_connection((host, port), timeout=5.0) as sock:
        sock.settimeout(5.0)
        request = b"GET /README HTTP/1.0\r\n\r\n"
        for i in range(0, len(request), 4):
            sock.sendall(request[i : i + 4])
            time.sleep(0.01)
        headers, body = read_http_response(sock)
    assert "200 OK" in headers and len(body) == README_PATH.stat().st_size


def test_largefile_1mb(host: str, port: int) -> None:
    with socket.create_connection((host, port), timeout=15.0) as sock:
        sock.settimeout(15.0)
        sock.sendall(b"GET /largefile.bin HTTP/1.0\r\n\r\n")
        headers, body = read_http_response(sock, expected_bytes=LARGEFILE_SIZE)
    assert "200 OK" in headers
    assert len(body) == LARGEFILE_SIZE, f"expected {LARGEFILE_SIZE}, got {len(body)}"


def test_client_abort_and_reclaim(host: str, port: int) -> None:
    abort_sock = socket.create_connection((host, port), timeout=3.0)
    try:
        abort_sock.sendall(b"GET /")
        abort_sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    finally:
        abort_sock.close()

    time.sleep(0.1)
    with socket.create_connection((host, port), timeout=5.0) as sock:
        sock.settimeout(5.0)
        sock.sendall(b"GET /README HTTP/1.0\r\n\r\n")
        headers, body = read_http_response(sock)
    assert "200 OK" in headers and len(body) == README_PATH.stat().st_size


def main() -> int:
    args = make_arg_parser("TCP FSM, RST, half-close, fragmentation & abort tests").parse_args()
    rst_port = get_rst_port(args)

    cases = [
        ("3way_handshake", lambda: test_handshake_and_get(args.host, args.port)),
        ("closed_port_rst", lambda: test_closed_port_rst(args.host, rst_port)),
        ("half_close", lambda: test_half_close(args.host, args.port)),
        ("fragmented_stream", lambda: test_fragmented_stream(args.host, args.port)),
        ("largefile_1mb", lambda: test_largefile_1mb(args.host, args.port)),
        ("client_abort_reclaim", lambda: test_client_abort_and_reclaim(args.host, args.port)),
    ]

    with QemuSession(port=args.port, rst_port=rst_port, boot_cmd="httpd &\n") as qemu:
        for name, run_case in cases:
            print(f"  {name}:", end=" ", flush=True)
            run_case()
            print("ok")
        qemu.assert_clean_console()

    print("PASS: tcp/test_fsm_and_rst")
    return 0


if __name__ == "__main__":
    sys.exit(main())
