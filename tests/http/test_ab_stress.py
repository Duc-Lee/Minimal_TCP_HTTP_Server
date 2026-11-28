#!/usr/bin/env python3
# kiem thu chiu tai 50 ket noi dong thoi, so sanh chu ky cpu sendfile va kiem toan zero-leak

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
import re
import socket
import sys
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from common.qemu import start_qemu, stop_qemu
from common.http import read_http_response


def read_text(path):
    if not os.path.exists(path):
        return ""
    with open(path, "r", errors="replace") as f:
        return f.read()


def test_concurrent_50(host, port, total_reqs=200, concurrency=50):
    print(f"test_concurrent_{concurrency} ({total_reqs} reqs):", end=" ", flush=True)
    req = f"GET /index.html HTTP/1.0\r\nHost: {host}\r\n\r\n".encode()

    def fetch(_):
        for attempt in range(2):
            try:
                s = socket.create_connection((host, port), timeout=30.0)
                s.sendall(req)
                hdr, body = read_http_response(s)
                s.close()
                if "200 OK" in hdr and len(body) > 0:
                    return True
            except Exception:
                pass
        return False

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        results = list(pool.map(fetch, range(total_reqs)))
    elapsed = time.time() - t0

    ok_cnt = sum(1 for r in results if r)
    assert ok_cnt == total_reqs, f"chi thanh cong {ok_cnt}/{total_reqs}"
    print(f"ok ({ok_cnt}/{total_reqs} trong {elapsed:.2f}s)")


def test_zero_leak_after_burst(proc, log_path):
    print("test_memaudit_after_50_conns:", end=" ", flush=True)
    pos = len(read_text(log_path))
    proc.stdin.write(b"memaudit -f -w 25\n")
    proc.stdin.flush()

    deadline = time.time() + 30.0
    verdict = None
    while time.time() < deadline:
        chunk = read_text(log_path)[pos:]
        m = re.search(r"memaudit: (PASS|FAIL) leaked=(-?\d+) zombie=(\d+)", chunk)
        if m:
            verdict = m
            break
        time.sleep(0.25)

    assert verdict and verdict.group(1) == "PASS", f"memaudit fail:\n{read_text(log_path)[pos:]}"
    assert int(verdict.group(2)) == 0 and int(verdict.group(3)) == 0
    print("ok (leaked=0, zombie=0)")


def measure_httpd_cycles(host, port, flags, log_path, ref_sha):
    proc = start_qemu(boot_cmd=f"httpd {flags} &\n", log_file=log_path, port=port, rst_port=port + 1)
    try:
        # lam nong arp truoc khi do
        s0 = socket.create_connection((host, port), timeout=15.0)
        s0.sendall(f"GET /README HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
        read_http_response(s0)
        s0.close()
        time.sleep(0.2)
        pos = len(read_text(log_path))

        for _ in range(2):
            s = socket.create_connection((host, port), timeout=20.0)
            s.sendall(f"GET /largefile.bin HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
            hdr, body = read_http_response(s, expected_bytes=1048576)
            s.close()
            assert "200 OK" in hdr and len(body) == 1048576
            assert hashlib.sha256(body).hexdigest() == ref_sha
            time.sleep(0.2)
    finally:
        stop_qemu(proc)

    txt = read_text(log_path)[pos:]
    vals = [int(x) for x in re.findall(r"\[bench\].*file=largefile\.bin.*cycles=(\d+)", txt)]
    assert vals, f"khong doc duoc chu ky cpu tu log:\n{txt[-500:]}"
    return sum(vals) / len(vals)


def test_sendfile_cpu_savings(host, base_port):
    print("test_sendfile_cpu_savings:", end=" ", flush=True)
    with open("user/largefile.bin", "rb") as f:
        ref_sha = hashlib.sha256(f.read()).hexdigest()

    rw_cyc = measure_httpd_cycles(host, base_port + 20, "-r -b", "/tmp/test_rw_cyc.log", ref_sha)
    sf_cyc = measure_httpd_cycles(host, base_port + 22, "-b", "/tmp/test_sf_cyc.log", ref_sha)
    saved = (rw_cyc - sf_cyc) * 100.0 / rw_cyc
    assert sf_cyc < rw_cyc and saved >= 25.0, f"muc tiet kiem thap: {saved:.1f}% (rw={rw_cyc:.0f}, sf={sf_cyc:.0f})"
    print(f"ok (giam {saved:.1f}% chu ky cpu: {rw_cyc/1e6:.1f}M -> {sf_cyc/1e6:.1f}M)")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=20080)
    args = parser.parse_args()

    log_path = "/tmp/test_ab_stress.log"
    proc = start_qemu(boot_cmd="httpd &\n", log_file=log_path, port=args.port, rst_port=args.port + 1)
    try:
        test_concurrent_50(args.host, args.port, total_reqs=200, concurrency=50)
        test_zero_leak_after_burst(proc, log_path)
    finally:
        stop_qemu(proc)

    test_sendfile_cpu_savings(args.host, args.port)
    print("all ab stress & sendfile benchmark tests passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
