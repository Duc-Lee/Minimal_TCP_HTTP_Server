"""Shared HTTP client, checksum, and memaudit parsing helpers."""

from __future__ import annotations

import hashlib
import os
import re
import socket
import subprocess
import time
from pathlib import Path
from typing import Any, Optional, Union

from tests.common.qemu import QemuSession


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Union[str, Path]) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_http_response(sock: socket.socket, expected_bytes: int = 0) -> tuple[str, bytes]:
    """Read an HTTP response (headers + body) from an open TCP socket."""
    raw = bytearray()
    while b"\r\n\r\n" not in raw:
        chunk = sock.recv(1024)
        if not chunk:
            break
        raw.extend(chunk)

    sep = raw.find(b"\r\n\r\n")
    if sep == -1:
        return raw.decode("utf-8", "ignore"), b""

    headers = bytes(raw[:sep]).decode("utf-8", "ignore")
    body = bytearray(raw[sep + 4 :])

    content_len: Optional[int] = None
    for line in headers.splitlines():
        if line.lower().startswith("content-length:"):
            try:
                content_len = int(line.split(":", 1)[1].strip())
            except ValueError:
                pass

    if expected_bytes > 0:
        content_len = expected_bytes

    if content_len is not None:
        while len(body) < content_len:
            chunk = sock.recv(min(8192, content_len - len(body)))
            if not chunk:
                break
            body.extend(chunk)
    else:
        # No Content-Length header: read until EOF (HTTP/1.0 close-delimited response)
        while True:
            chunk = sock.recv(8192)
            if not chunk:
                break
            body.extend(chunk)

    return headers, bytes(body)


def http_get(
    host: str,
    port: int,
    path: str = "/README",
    version: str = "1.1",
    extra_headers: Optional[list[str]] = None,
    expected_bytes: int = 0,
    timeout: float = 10.0,
) -> tuple[str, bytes]:
    """Perform a single one-shot HTTP GET request over a raw TCP socket."""
    lines = [f"GET {path} HTTP/{version}", f"Host: {host}"]
    if version == "1.1":
        lines.append("Connection: close")
    if extra_headers:
        lines.extend(extra_headers)
    payload = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8")

    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(payload)
        return read_http_response(sock, expected_bytes=expected_bytes)


def curl_download(
    url: str,
    dest_path: Optional[Union[str, Path]] = None,
    timeout: int = 60,
) -> tuple[str, int, float, int]:
    """Download a URL with curl (bypassing proxies) and return (http_code, size, elapsed, rc)."""
    output_path = str(dest_path) if dest_path is not None else os.devnull
    if dest_path is not None and os.path.exists(output_path):
        os.remove(output_path)

    started = time.monotonic()
    proc = subprocess.run(
        [
            "curl",
            "-s",
            "--noproxy", "*",
            "-o", output_path,
            "-m", str(timeout),
            "-w", "%{http_code} %{size_download} %{time_total}",
            url,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    elapsed = time.monotonic() - started
    fields = (proc.stdout or "").strip().split()
    code = fields[0] if fields else "000"
    size = int(fields[1]) if len(fields) > 1 and fields[1].isdigit() else 0
    return code, size, elapsed, proc.returncode


def parse_memaudit(output: str) -> dict[str, Any]:
    """Parse structured fields from xv6 `memaudit` console output."""
    result: dict[str, Any] = {}
    patterns = {
        "pool": r"mbuf pool : total=(\d+) free=(\d+) \(walk=(\d+)\)",
        "e1000": (
            r"e1000\s+:\s+rx_ring=(\d+) tx_inflight=(\d+) loss=(\d+)% "
            r"tx_pkts=(\d+) tx_loss_sim=(\d+)"
        ),
        "tcp": (
            r"tcp\s+:\s+pcb_free=(\d+)/(\d+) listen=(\d+) conns=(\d+) "
            r"time_wait=(\d+) zombie=(\d+) rtx_mbufs=(\d+) ooo_mbufs=(\d+)"
        ),
        "accounted": r"doi chieu : .*= (\d+)/(\d+)",
        "min_free": r"min_free=(\d+)",
    }
    for key, pattern in patterns.items():
        matches = re.findall(pattern, output)
        if matches:
            result[key] = matches[-1]

    verdicts = re.findall(r"memaudit: (PASS|FAIL) leaked=(-?\d+) zombie=(\d+)", output)
    if verdicts:
        verdict, leaked, zombie = verdicts[-1]
        result["verdict"] = verdict
        result["leaked"] = int(leaked)
        result["zombie"] = int(zombie)

    return result


def run_memaudit(
    qemu: QemuSession,
    wait_sec: int = 25,
    flush: bool = False,
) -> tuple[bool, dict[str, Any], str]:
    """Run `memaudit` inside xv6 and verify zero-leak verdict."""
    flags = []
    if flush:
        flags.append("-f")
    if wait_sec > 0:
        flags.extend(["-w", str(wait_sec)])
    cmd = "memaudit" + (" " + " ".join(flags) if flags else "")
    output = qemu.run_cmd(cmd, until=r"memaudit: (PASS|FAIL)", timeout=wait_sec + 15.0)
    parsed = parse_memaudit(output)
    ok = (
        parsed.get("verdict") == "PASS"
        and parsed.get("leaked") == 0
        and parsed.get("zombie") == 0
    )
    return ok, parsed, output
