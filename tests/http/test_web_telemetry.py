#!/usr/bin/env python3
# Kiem thu Web Telemetry Dashboard, /api/metrics, /api/events va tcptrace Tuan 7 (TV3)

import argparse
import hashlib
import json
import os
import socket
import sys
import time

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.append(os.path.join(ROOT_DIR, "tests"))
sys.path.append(os.path.join(ROOT_DIR, "scripts"))

from common.http import read_http_response
from common.qemu import start_qemu, stop_qemu
from plot_cwnd import parse_json_events

LOG_PATH = "/tmp/test_web_telemetry.log"
LARGE_FILE = os.path.join(ROOT_DIR, "user", "largefile.bin")


def read_log():
    if not os.path.exists(LOG_PATH):
        return ""
    with open(LOG_PATH, "r", errors="replace") as f:
        return f.read()


def wait_log(proc, pat, timeout=12.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        txt = read_log()
        if pat in txt:
            return txt
        if proc and proc.poll() is not None:
            break
        time.sleep(0.2)
    return read_log()


def http_req(sock, host, path, close=False):
    conn_hdr = "Connection: close\r\n" if close else "Connection: keep-alive\r\n"
    req = f"GET {path} HTTP/1.1\r\nHost: {host}\r\n{conn_hdr}\r\n".encode()
    sock.sendall(req)
    return read_http_response(sock)


def test_dashboard_html(host, port):
    print("test_dashboard_html:", end=" ", flush=True)
    s = socket.create_connection((host, port), timeout=10)
    hdr, body = http_req(s, host, "/", close=True)
    s.close()
    assert "200 OK" in hdr, f"unexpected header: {hdr}"
    assert "text/html" in hdr
    html = body.decode("utf-8", errors="replace")
    for kw in ["/api/metrics", "cwndChart", "mbuf", "sendfile", "read/write"]:
        assert kw in html, f"missing keyword {kw} in index.html"
    print(f"ok ({len(body)} bytes)")


def test_metrics_polling_and_perf(host, port):
    print("test_metrics_polling_40x:", end=" ", flush=True)
    s = socket.create_connection((host, port), timeout=15)

    # poll lien tuc 40 lan tren 1 ket noi HTTP/1.1 Keep-Alive (khong TIME_WAIT spam)
    last_json = None
    for idx in range(40):
        hdr, body = http_req(s, host, "/api/metrics", close=False)
        assert "200 OK" in hdr, f"poll {idx} bad hdr: {hdr}"
        assert "application/json" in hdr
        assert "no-store" in hdr.lower()
        data = json.loads(body.decode("utf-8"))
        for k in ["ts_ms", "cc_mode", "cc_name", "loss_rate", "mem", "nic", "fsm", "conn", "perf", "samples"]:
            assert k in data, f"missing key {k}"
        assert data["mem"]["total"] == 512
        for mk in ["free", "min_free", "rtx", "ooo", "arp", "leaked"]:
            assert mk in data["mem"]
        for nk in ["tx_pkts", "rx_pkts", "tx_drop_sim", "rx_nombuf"]:
            assert nk in data["nic"]
        last_json = data

    assert last_json is not None
    print(f"ok (40/40 keep-alive polls, free={last_json['mem']['free']}/512)")

    # tai largefile.bin bang sendfile va ?rw=1 tren cung worker keep-alive
    print("test_sendfile_vs_rw_metrics:", end=" ", flush=True)
    with open(LARGE_FILE, "rb") as f:
        expected_sha = hashlib.sha256(f.read()).hexdigest()

    hdr_sf, body_sf = http_req(s, host, "/largefile.bin", close=False)
    assert "200 OK" in hdr_sf
    assert len(body_sf) == 1048576, f"bad sendfile size: {len(body_sf)}"
    assert hashlib.sha256(body_sf).hexdigest() == expected_sha

    hdr_rw, body_rw = http_req(s, host, "/largefile.bin?rw=1", close=False)
    assert "200 OK" in hdr_rw
    assert len(body_rw) == 1048576, f"bad rw size: {len(body_rw)}"
    assert hashlib.sha256(body_rw).hexdigest() == expected_sha

    # doc /api/metrics ngay tren ket noi keep-alive do de xac nhan perf cycles
    hdr_m, body_m = http_req(s, host, "/api/metrics", close=True)
    s.close()
    assert "200 OK" in hdr_m
    m = json.loads(body_m.decode("utf-8"))
    sf_cyc = m["perf"]["sendfile_cycles"]
    rw_cyc = m["perf"]["readwrite_cycles"]
    assert sf_cyc > 0 and rw_cyc > 0, f"expected positive cycles, got sf={sf_cyc}, rw={rw_cyc}"
    assert sf_cyc < rw_cyc, f"expected sendfile < readwrite, got sf={sf_cyc}, rw={rw_cyc}"
    saved = 100.0 * (rw_cyc - sf_cyc) / rw_cyc
    print(f"ok (sendfile={sf_cyc} < rw={rw_cyc}, saved={saved:.1f}%)")


def test_events_endpoint(host, port):
    print("test_events_endpoint:", end=" ", flush=True)
    s = socket.create_connection((host, port), timeout=10)
    hdr, body = http_req(s, host, "/api/events?n=64", close=True)
    s.close()
    assert "200 OK" in hdr
    assert "application/json" in hdr
    payload = json.loads(body.decode("utf-8"))
    assert "events" in payload and len(payload["events"]) > 0
    trace = parse_json_events(payload)
    assert trace is not None and len(trace["cwnds"]) > 0
    print(f"ok (events={len(payload['events'])}, total={payload.get('total_events')})")


def test_tcptrace_and_audit(proc):
    print("test_tcptrace_and_memaudit:", end=" ", flush=True)
    assert proc is not None and proc.stdin is not None
    proc.stdin.write(b"tcptrace -p 1\n")
    proc.stdin.flush()
    txt = wait_log(proc, "[tcptrace - LIVE]", timeout=8.0)
    assert "[tcptrace - LIVE]" in txt, "missing tcptrace LIVE header"
    assert "cwnd spark" in txt, "missing cwnd sparkline"
    assert "fsm:" in txt, "missing FSM summary"

    proc.stdin.write(b"tcptrace 1\n")
    proc.stdin.flush()
    txt = wait_log(proc, "\033[32mleaked=0", timeout=8.0)
    assert "leaked=0" in txt

    proc.stdin.write(b"memaudit -f -w 5\n")
    proc.stdin.flush()
    txt = wait_log(proc, "memaudit: PASS leaked=0 zombie=0", timeout=10.0)
    assert "memaudit: PASS leaked=0 zombie=0" in txt, "memaudit failed"
    assert "panic" not in txt.lower() and "scause" not in txt.lower()
    print("ok (leaked=0, zombie=0)")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=20080)
    args = parser.parse_args()

    proc = start_qemu(boot_cmd="httpd &\n", log_file=LOG_PATH, port=args.port)
    if proc is None or proc.stdin is None:
        raise RuntimeError(f"Khong khoi dong duoc QEMU tren port {args.port}")
    try:
        wait_log(proc, "httpd: port 80", timeout=8.0)
        test_dashboard_html(args.host, args.port)
        test_metrics_polling_and_perf(args.host, args.port)
        test_events_endpoint(args.host, args.port)
        test_tcptrace_and_audit(proc)
        print("all week7 web telemetry tests passed")
        return 0
    finally:
        stop_qemu(proc)


if __name__ == "__main__":
    sys.exit(main())
