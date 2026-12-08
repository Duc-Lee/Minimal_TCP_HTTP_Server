"""Zero-copy sys_sendfile() correctness, 1 MB SHA-256 integrity & Keep-Alive framing tests."""

from __future__ import annotations

import socket
import sys
import time

from tests.common.http import http_get, read_http_response, sha256_bytes, sha256_file
from tests.common.qemu import (
    LARGEFILE_PATH,
    LARGEFILE_SIZE,
    QemuSession,
    README_PATH,
    get_rst_port,
    make_arg_parser,
)


def test_sendfile_small(host: str, port: int) -> None:
    headers, body = http_get(host, port, "/README", version="1.1", timeout=5.0)
    assert "200 OK" in headers
    assert len(body) == README_PATH.stat().st_size


def test_sendfile_1mb_sha256(host: str, port: int) -> float:
    expected_sha = sha256_file(LARGEFILE_PATH)
    started = time.monotonic()
    headers, body = http_get(
        host,
        port,
        "/largefile.bin",
        version="1.1",
        expected_bytes=LARGEFILE_SIZE,
        timeout=15.0,
    )
    elapsed = time.monotonic() - started
    assert "200 OK" in headers
    assert len(body) == LARGEFILE_SIZE, f"expected {LARGEFILE_SIZE}, got {len(body)}"
    assert sha256_bytes(body) == expected_sha, "SHA-256 mismatch on 1 MB sendfile download"
    return elapsed


def test_sendfile_keepalive(host: str, port: int) -> None:
    readme_size = README_PATH.stat().st_size
    with socket.create_connection((host, port), timeout=10.0) as sock:
        sock.settimeout(10.0)

        sock.sendall(f"GET /README HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
        headers, body = read_http_response(sock)
        assert "200 OK" in headers and len(body) == readme_size

        sock.sendall(f"GET /README HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
        headers, body = read_http_response(sock)
        assert "200 OK" in headers and len(body) == readme_size

        assert sock.recv(16) == b""


def main() -> int:
    args = make_arg_parser("Zero-copy sys_sendfile() functional & integrity tests").parse_args()
    rst_port = get_rst_port(args)

    with QemuSession(port=args.port, rst_port=rst_port, boot_cmd="httpd &\n") as qemu:
        print("  sendfile_small:", end=" ", flush=True)
        test_sendfile_small(args.host, args.port)
        print("ok")

        print("  sendfile_1mb_sha256:", end=" ", flush=True)
        elapsed = test_sendfile_1mb_sha256(args.host, args.port)
        print(f"ok ({elapsed:.2f}s)")

        print("  sendfile_keepalive:", end=" ", flush=True)
        test_sendfile_keepalive(args.host, args.port)
        print("ok")

        qemu.assert_clean_console()

    print("PASS: http/test_sendfile_zerocopy")
    return 0


if __name__ == "__main__":
    sys.exit(main())
