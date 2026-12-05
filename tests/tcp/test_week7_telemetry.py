#!/usr/bin/env python3
# Kiem thu Telemetry & Visualization Tuan 7 (TV2 - Phung Huy Hoang):
#   1. Selftest ring buffer su kien cwnd (SYS_tcpevents #36) & FSM 11 trang thai (netstat -E).
#   2. Thu thap du lieu thuc qua netstat -e -j va trace log khi tai largefile.bin (1 MB, loss 10%).
#   3. Kiem tra >= 128 su kien trong ring, rtt_us > 0, delivery_kbps > 0, BBR phases, zero leak.
#   4. Sinh do thi so sanh da thuat toan (--compare), pha BBR, --live va bao cao HTML tuong tac.

import argparse
import json
import os
import re
import subprocess
import sys
import time

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT_DIR, "tests"))
sys.path.insert(0, os.path.join(ROOT_DIR, "scripts"))

from common.qemu import start_qemu, stop_qemu
from plot_cwnd import (
    parse_json_events,
    parse_log,
    plot_comparison,
    plot_cwnd,
    write_interactive_html,
)

LOG_PATH = "/tmp/test_week7_telemetry.log"
DL_PATH = "/tmp/test_week7_dl.bin"
FILE_SIZE = 1048576


def read_log():
    if not os.path.exists(LOG_PATH):
        return ""
    with open(LOG_PATH, "r", errors="replace") as f:
        return f.read()


def curl_download(url, timeout=55):
    if os.path.exists(DL_PATH):
        os.remove(DL_PATH)
    t0 = time.time()
    res = subprocess.run(
        [
            "curl", "-s", "-o", DL_PATH, "-m", str(timeout),
            "-w", "%{http_code} %{size_download} %{time_total}",
            url,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    elapsed = time.time() - t0
    size = os.path.getsize(DL_PATH) if os.path.exists(DL_PATH) else 0
    ok = (res.returncode == 0 and size == FILE_SIZE)
    bw_kbps = (FILE_SIZE / 1024.0 / elapsed) if (ok and elapsed > 0) else 0.0
    return ok, elapsed, bw_kbps, size


def run_trace_transfer(proc, url, algo_code, loss_rate, trace_path, timeout=55):
    proc.stdin.write(f"setcc {algo_code}\nsetloss {loss_rate}\n".encode())
    proc.stdin.flush()
    time.sleep(0.5)

    start_pos = len(read_log())
    ok, elapsed, bw_kbps, size = curl_download(url, timeout=timeout)
    time.sleep(0.4)
    segment = read_log()[start_pos:]
    with open(trace_path, "w", encoding="utf-8") as f:
        f.write(segment)
    return ok, elapsed, bw_kbps, size


def main():
    parser = argparse.ArgumentParser(description="Test telemetry TCP ring buffer & visual plots (Week 7)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=20080)
    parser.add_argument("--rst-port", type=int, default=None)
    parser.add_argument("--full", action="store_true", help="Chay them Basic (setcc 2) va xuat anh vao doc/week_7")
    parser.add_argument("--save-doc", action="store_true", help="Luu bieu do & HTML report vao doc/week_7/")
    parser.add_argument("--terminal", action="store_true", help="In them bieu do ANSI TrueColor ra terminal")
    parser.add_argument("--no-open", action="store_true", help="Khong tu dong mo cua so anh")
    parser.add_argument("--width", type=int, default=0)
    args = parser.parse_args()

    rst_port = args.rst_port if args.rst_port is not None else args.port + 1
    save_doc = args.save_doc or args.full
    out_dir = os.path.join(ROOT_DIR, "doc", "week_7") if save_doc else "/tmp/week7_plots"
    os.makedirs(out_dir, exist_ok=True)

    url = f"http://{args.host}:{args.port}/largefile.bin"
    reno_trace = "/tmp/week7_reno_loss10.log"
    bbr_trace = "/tmp/week7_bbr_loss10.log"
    basic_trace = "/tmp/week7_basic_loss10.log"
    json_out = os.path.join(out_dir, "tcpevents_snapshot.json")

    proc = start_qemu(boot_cmd=None, log_file=LOG_PATH, port=args.port, rst_port=rst_port)
    try:
        # 1. Kiem thu kernel ring buffer & FSM selftest qua netstat -E
        print("1. Kernel event ring buffer & FSM selftest (netstat -E):", flush=True)
        proc.stdin.write(b"netstat -E\n")
        proc.stdin.flush()
        time.sleep(1.2)
        log_after_selftest = read_log()
        if "netstat -E: PASS" not in log_after_selftest:
            print("FAIL: netstat -E khong PASS\n" + log_after_selftest[-800:])
            return 1
        print("  netstat -E: ok", flush=True)

        # Khoi dong HTTP server
        proc.stdin.write(b"httpd &\n")
        proc.stdin.flush()
        time.sleep(1.2)

        # 2. Chay cac phien tai 1 MB o loss 10% va thu trace log + su kien kernel ring
        stats = {}
        if args.full:
            print("2a. Basic TCP baseline (loss 10%, timeout 20s):", flush=True)
            ok, elapsed, bw, sz = run_trace_transfer(proc, url, 2, 10, basic_trace, timeout=20)
            stats["Basic"] = (ok, elapsed, bw, sz)
            print(f"  Basic: ok={ok} t={elapsed:.2f}s size={sz}B bw={bw:.1f} KB/s", flush=True)
            time.sleep(0.8)

        print("2b. TCP Reno (loss 10%, 1 MB):", flush=True)
        ok_r, t_r, bw_r, sz_r = run_trace_transfer(proc, url, 0, 10, reno_trace, timeout=45)
        stats["Reno"] = (ok_r, t_r, bw_r, sz_r)
        print(f"  Reno : ok={ok_r} t={t_r:.2f}s size={sz_r}B bw={bw_r:.1f} KB/s", flush=True)
        if not ok_r:
            print("FAIL: Reno khong tai du 1 MB")
            return 1
        time.sleep(0.5)

        print("2c. Google BBR (loss 10%, 1 MB):", flush=True)
        ok_b, t_b, bw_b, sz_b = run_trace_transfer(proc, url, 1, 10, bbr_trace, timeout=35)
        stats["BBR"] = (ok_b, t_b, bw_b, sz_b)
        print(f"  BBR  : ok={ok_b} t={t_b:.2f}s size={sz_b}B bw={bw_b:.1f} KB/s", flush=True)
        if not ok_b:
            print("FAIL: BBR khong tai du 1 MB")
            return 1
        time.sleep(0.6)

        # 3. Doc su kien truc tiep tu syscall SYS_tcpevents qua netstat -e 256 -j
        print("3. Doc kernel event ring buffer & FSM counts qua netstat -e 256 -j:", flush=True)
        pos_json = len(read_log())
        proc.stdin.write(b"netstat -e 256 -j\n")
        proc.stdin.flush()

        m_json = None
        json_segment = ""
        deadline = time.time() + 10.0
        while time.time() < deadline:
            json_segment = read_log()[pos_json:]
            m_json = re.search(r'(\{"total_events":[^\r\n]+\]\}[\r\n])', json_segment)
            if m_json:
                break
            time.sleep(0.25)
        if not m_json:
            print("FAIL: khong doc duoc tron ven JSON tu netstat -e -j:\n" + json_segment[-1000:])
            return 1
        ev_payload = json.loads(m_json.group(1).strip())
        with open(json_out, "w", encoding="utf-8") as f:
            json.dump(ev_payload, f, indent=2)

        # Kiem tra FSM invariants & ring population
        ev_count = len(ev_payload.get("events", []))
        fsm = ev_payload.get("fsm", [])
        zombie = ev_payload.get("zombie", -1)
        if len(fsm) != 11 or (sum(fsm) + zombie) != 32:
            print(f"FAIL: FSM pool invariant mismatch fsm={fsm} zombie={zombie}")
            return 1
        if zombie != 0 or fsm[1] < 1:
            print(f"FAIL: unexpected FSM counts fsm={fsm} zombie={zombie}")
            return 1
        if ev_count < 128:
            print(f"FAIL: expected >= 128 events captured in ring, got {ev_count}")
            return 1

        parsed_ring = parse_json_events(ev_payload)
        if not parsed_ring or max(parsed_ring["rtt_us"]) <= 0 or max(parsed_ring["kbps"]) <= 0:
            print("FAIL: su kien ring buffer thieu gia tri rtt_us hoac delivery_kbps")
            return 1
        bbr_phases_seen = sorted({e.get("phase") for e in ev_payload["events"] if e.get("cc") == "BBR"})
        print(
            f"  ring_events={ev_count} total_recorded={ev_payload['total_events']} "
            f"fsm_listen={fsm[1]} fsm_free={ev_payload['pcb_free']} zombie={zombie} "
            f"bbr_phases={bbr_phases_seen}",
            flush=True,
        )

        # 4. Kiem toan zero memory leak
        pos_mem = len(read_log())
        proc.stdin.write(b"memaudit -f\n")
        proc.stdin.flush()
        time.sleep(0.8)
        mem_seg = read_log()[pos_mem:]
        if "leaked=0" not in mem_seg:
            print("FAIL: memaudit phat hien ro ri sau telemetry:\n" + mem_seg)
            return 1
        print("  memaudit: leaked=0 (PASS)", flush=True)
    finally:
        stop_qemu(proc)

    # 5. Kiem tra plot_cwnd.py: ve do thi pha BBR, Reno, Overlay Comparison va Interactive HTML
    print("4. Sinh bieu do so sanh, to pha BBR va bao cao HTML tuong tac:", flush=True)
    show_gui = save_doc and (not args.no_open)
    show_term = args.terminal

    reno_data = parse_log(reno_trace, cc_hint="Reno")
    bbr_data = parse_log(bbr_trace, cc_hint="BBR")
    series = []
    if args.full and os.path.exists(basic_trace):
        basic_data = parse_log(basic_trace, fail_on_empty=False, cc_hint="Basic")
        if basic_data:
            series.append(("Basic (Fixed 16 MSS)", basic_data))
    series.append(("TCP Reno (RFC 5681)", reno_data))
    series.append(("Google BBR (4-Phase)", bbr_data))

    cmp_png = os.path.join(out_dir, "cwnd_compare_loss10.png")
    bbr_png = os.path.join(out_dir, "cwnd_bbr_phases_loss10.png")
    reno_png = os.path.join(out_dir, "cwnd_reno_loss10.png")
    html_path = os.path.join(out_dir, "visual_report.html")

    plot_cwnd(
        reno_data,
        reno_png,
        title="TCP Reno Congestion Window at 10% Loss (Week 7)",
        show_gui=False,
        show_terminal=False,
    )
    plot_cwnd(
        bbr_data,
        bbr_png,
        title="Google BBR Phase-Shaded cwnd at 10% Loss (Week 7)",
        show_gui=show_gui,
        show_terminal=show_term,
        term_width=args.width,
    )
    plot_comparison(
        series,
        cmp_png,
        title="Overlay Comparison at 10% Loss: Basic vs TCP Reno vs Google BBR (Week 7)",
        align="time",
        show_gui=show_gui,
        show_terminal=show_term,
        term_width=args.width,
    )
    write_interactive_html(
        series,
        html_path,
        title="xv6-riscv Week 7 Interactive Report: Basic vs Reno vs Google BBR (10% Loss)",
    )

    # 6. Kiem tra che do --live doc tu JSON/log trong thoi gian ngan (smoke check)
    live_png = "/tmp/week7_live_smoke.png"
    live_res = subprocess.run(
        [
            sys.executable,
            os.path.join(ROOT_DIR, "scripts", "plot_cwnd.py"),
            "--live",
            "--interval", "0.3",
            "--duration", "0.6",
            "-i", json_out,
            "-o", live_png,
            "--no-open",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=15,
    )
    if live_res.returncode != 0 or not os.path.exists(live_png):
        print(f"FAIL: plot_cwnd --live that bai: {live_res.stderr}")
        return 1

    for path in (cmp_png, bbr_png, reno_png, live_png, html_path):
        if not os.path.exists(path) or os.path.getsize(path) < 1024:
            print(f"FAIL: file dau ra khong hop le: {path}")
            return 1

    with open(html_path, "r", encoding="utf-8") as f:
        html_txt = f.read()
    if "SERIES =" not in html_txt or "<canvas id=\"chart\">" not in html_txt:
        print("FAIL: interactive HTML thieu du lieu hoac canvas")
        return 1

    print(f"PASS: Telemetry Tuan 7 & Visual Comparison hoan tat ({out_dir})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
