"""HTTP/1.1 compliance: default route, 204 favicon, Keep-Alive, long headers & 8-worker pool."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import socket
import sys

from tests.common.http import http_get, read_http_response
from tests.common.qemu import (
    QemuSession,
    README_PATH,
    get_rst_port,
    make_arg_parser,
)


def test_root_and_mime(host: str, port: int) -> None:
    headers, body = http_get(host, port, "/", version="1.1", timeout=5.0)
    assert "200 OK" in headers, f"GET / failed: {headers}"
    assert "text/plain" in headers or "text/html" in headers, f"unexpected Content-Type: {headers}"
    assert len(body) > 0


def test_favicon_204(host: str, port: int) -> None:
    headers, body = http_get(host, port, "/favicon.ico", version="1.1", timeout=5.0)
    assert "204 No Content" in headers, f"expected 204, got: {headers}"
    assert len(body) == 0


def test_keep_alive_pipeline(host: str, port: int) -> None:
    readme_size = README_PATH.stat().st_size
    with socket.create_connection((host, port), timeout=5.0) as sock:
        sock.settimeout(5.0)

        sock.sendall(f"GET /README HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
        headers, body = read_http_response(sock)
        assert "200 OK" in headers and len(body) == readme_size

        sock.sendall(f"GET /favicon.ico HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
        headers, body = read_http_response(sock)
        assert "204 No Content" in headers and len(body) == 0

        sock.sendall(f"GET /README HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
        headers, body = read_http_response(sock)
        assert "200 OK" in headers and "text/plain" in headers and len(body) == readme_size

        assert sock.recv(16) == b"", "server did not close connection after Connection: close"


def test_long_browser_headers(host: str, port: int) -> None:
    cookie = "token=" + ("a" * 1200)
    headers, body = http_get(
        host,
        port,
        "/README",
        version="1.1",
        extra_headers=[f"Cookie: {cookie}"],
        timeout=5.0,
    )
    assert "200 OK" in headers and len(body) == README_PATH.stat().st_size


def test_worker_concurrency(host: str, port: int) -> None:
    readme_size = README_PATH.stat().st_size

    def send_request(_: int) -> bool:
        try:
            headers, body = http_get(host, port, "/README", version="1.1", timeout=5.0)
            return "200 OK" in headers and len(body) == readme_size
        except Exception:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(send_request, range(8)))
    assert all(results), f"worker concurrency failed: {sum(results)}/8 ok"


def main() -> int:
    args = make_arg_parser("HTTP/1.1 Keep-Alive, MIME, header & worker concurrency tests").parse_args()
    rst_port = get_rst_port(args)

    cases = [
        ("root_and_mime", lambda: test_root_and_mime(args.host, args.port)),
        ("favicon_204", lambda: test_favicon_204(args.host, args.port)),
        ("keep_alive_multiple", lambda: test_keep_alive_pipeline(args.host, args.port)),
        ("long_browser_headers", lambda: test_long_browser_headers(args.host, args.port)),
        ("worker_concurrency_8", lambda: test_worker_concurrency(args.host, args.port)),
    ]

    with QemuSession(port=args.port, rst_port=rst_port, boot_cmd="httpd &\n") as qemu:
        for name, run_case in cases:
            print(f"  {name}:", end=" ", flush=True)
            run_case()
            print("ok")
        qemu.assert_clean_console()

    print("PASS: http/test_http11_keepalive")
    return 0


if __name__ == "__main__":
    sys.exit(main())
