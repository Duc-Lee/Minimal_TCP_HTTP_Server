#!/usr/bin/env python3
# Kiem thu Telemetry L2/L3 & Giam sat truc quan mbuf Tuan 7 (TV1 - Nguyen Vu Hiep):
#   1. Kiem tra memaudit -j luc boot: JSON hop le, 512/512, free=480, rx=32, leaked=0.
#   2. Kiem chung KPI Polling Overhead: so sanh tai 1 MB (loss 10%, BBR) khi TAT vs BAT
#      memaudit -w -j -i 3 (polling 300ms bang NETAUDIT_FAST) -> rx_nombuf == 0.
#   3. Kich ban Demo mat goi dong (setloss 0 -> 10 -> 20 [8 clients] -> 0) dong thoi ghi
#      chuoi telemetry 300ms qua memaudit -w -j -> kiem tra tx_bytes, rx_bytes, tx_drop_sim,
#      rx_ring_peak, tx_peak, arp_resolve, arp_miss, rto_backoff va hoi phuc 480/512 (leaked=0).
#   4. Kiem tra thanh mau ANSI cua memaudit -w (-C -n 5) trong luc truyen tai.
#   5. (Tuy chon --save-doc) Luu chuoi JSON va sinh bieu do PNG vao doc/week_7/.

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT_DIR, "tests"))

from common.qemu import start_qemu, stop_qemu

LOG_PATH = "/tmp/test_week7_tv1_telemetry.log"
DL_PATH = "/tmp/test_week7_tv1_dl.bin"
FILE_SIZE = 1048576


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def read_log():
    if not os.path.exists(LOG_PATH):
        return ""
    with open(LOG_PATH, "r", errors="replace") as f:
        return f.read()


def send_cmd(proc, cmd, until=None, timeout=10.0):
    start = len(read_log())
    proc.stdin.write((cmd + "\n").encode())
    proc.stdin.flush()
    if until is None:
        time.sleep(0.3)
        return read_log()[start:]
    deadline = time.time() + timeout
    while time.time() < deadline:
        chunk = read_log()[start:]
        if re.search(until, chunk):
            time.sleep(0.15)
            return read_log()[start:]
        if proc.poll() is not None:
            break
        time.sleep(0.15)
    return read_log()[start:]


def extract_json_lines(text):
    items = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        idx = line.find('{"ts_us":')
        if idx < 0:
            continue
        cand = line[idx:]
        end = cand.rfind("}}")
        if end < 0:
            continue
        cand = cand[: end + 2]
        try:
            obj = json.loads(cand)
            if "mem" in obj and "nic" in obj and "arp" in obj and "tcp" in obj:
                items.append(obj)
        except json.JSONDecodeError:
            continue
    return items


def curl_download(url, timeout=45, out_path=DL_PATH):
    if out_path != "/dev/null" and os.path.exists(out_path):
        os.remove(out_path)
    t0 = time.time()
    r = subprocess.run(
        [
            "curl", "-s", "-o", out_path, "-m", str(timeout),
            "-w", "%{http_code} %{size_download} %{time_total}",
            url,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    elapsed = time.time() - t0
    parts = r.stdout.strip().split()
    code = parts[0] if parts else "000"
    size = int(parts[1]) if len(parts) > 1 else 0
    return code, size, elapsed


def _plot_with_pil(samples, png_path):
    from PIL import Image, ImageDraw, ImageFont

    W, H = 1120, 720
    img = Image.new("RGB", (W, H), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    def load_font(size):
        for p in (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ):
            if os.path.exists(p):
                try:
                    return ImageFont.truetype(p, size)
                except Exception:
                    pass
        return ImageFont.load_default()

    f_title = load_font(16)
    f_sub = load_font(12)
    f_small = load_font(11)

    t0 = samples[0]["ts_us"]
    ts = [(s["ts_us"] - t0) / 1e6 for s in samples]
    t_max = max(ts[-1], 0.5)
    free = [s["mem"]["free"] for s in samples]
    min_free = [s["mem"]["min_free"] for s in samples]
    tx_rtx = [s["mem"]["tx"] + s["mem"]["rtx"] for s in samples]
    rx_ring = [s["mem"]["rx"] for s in samples]
    tx_kbps = [s["nic"]["tx_kbps"] for s in samples]
    drop_sim = [s["nic"]["tx_drop_sim"] for s in samples]
    loss_rate = [s["loss_rate"] for s in samples]

    draw.text(
        (24, 14),
        "Week 7 (TV1) - Live 512 mbuf Pool & E1000 Telemetry (setloss 0% -> 10% -> 20% [8 Clients] -> 0%)",
        fill=(25, 25, 25),
        font=f_title,
    )

    x0, x1 = 80, W - 90
    p1_y0, p1_y1 = 56, 360
    p2_y0, p2_y1 = 415, 675

    def tx_px(t):
        return int(x0 + (t / t_max) * (x1 - x0))

    def shade_box(y0, y1, draw_labels=False):
        loss_colors = {0: (232, 245, 233), 10: (255, 248, 225), 20: (255, 235, 238)}
        start_i = 0
        for i in range(1, len(ts) + 1):
            if i == len(ts) or loss_rate[i] != loss_rate[start_i]:
                lr = loss_rate[start_i]
                col = loss_colors.get(lr, (252, 228, 236))
                xa = tx_px(ts[start_i])
                xb = tx_px(ts[i - 1] if i == len(ts) else ts[i])
                draw.rectangle([xa, y0, xb, y1], fill=col)
                if draw_labels and (xb - xa) >= 48:
                    lbl = f"Loss {lr}%"
                    draw.text(((xa + xb) // 2 - 22, y0 + 5), lbl, fill=(70, 70, 70), font=f_small)
                start_i = i

    def draw_polyline(ys, y_min, y_max, y0, y1, color, width=2):
        pts = []
        span = max(y_max - y_min, 1)
        for t, y in zip(ts, ys):
            px = tx_px(t)
            py = int(y1 - ((y - y_min) / span) * (y1 - y0))
            py = max(y0, min(y1, py))
            pts.append((px, py))
        if len(pts) >= 2:
            draw.line(pts, fill=color, width=width)

    # Panel 1: 512 mbuf Pool
    shade_box(p1_y0, p1_y1, draw_labels=True)
    for yv in (0, 128, 256, 384, 480, 512):
        py = int(p1_y1 - (yv / 520.0) * (p1_y1 - p1_y0))
        draw.line([(x0, py), (x1, py)], fill=(215, 215, 215), width=1)
        draw.text((28, py - 6), f"{yv:3d}", fill=(80, 80, 80), font=f_small)
    draw.rectangle([x0, p1_y0, x1, p1_y1], outline=(100, 100, 100), width=1)
    draw.text((x0, p1_y0 - 18), "Panel 1: 512 mbuf Pool Distribution (300ms NETAUDIT_FAST)", fill=(30, 30, 30), font=f_sub)

    draw_polyline(free, 0, 520, p1_y0, p1_y1, (46, 125, 50), width=3)
    draw_polyline(min_free, 0, 520, p1_y0, p1_y1, (106, 27, 154), width=2)
    draw_polyline(tx_rtx, 0, 520, p1_y0, p1_y1, (216, 67, 21), width=2)
    draw_polyline(rx_ring, 0, 520, p1_y0, p1_y1, (2, 119, 189), width=2)

    # Legend panel 1 (can le khong de chu)
    leg1 = [
        ("mbuf_free", (46, 125, 50), 92),
        ("min_free", (106, 27, 154), 86),
        ("TX + RTX", (216, 67, 21), 88),
        ("RX Ring (32)", (2, 119, 189), 100),
    ]
    lx = x1 - sum(w for _, _, w in leg1)
    for name, col, step_w in leg1:
        draw.line([(lx, p1_y0 - 11), (lx + 14, p1_y0 - 11)], fill=col, width=3)
        draw.text((lx + 18, p1_y0 - 17), name, fill=(40, 40, 40), font=f_small)
        lx += step_w

    # Panel 2: TX Throughput (KB/s) & Cumulative tx_drop_sim
    shade_box(p2_y0, p2_y1, draw_labels=False)
    max_kbps = max(max(tx_kbps), 100)
    min_drop = min(drop_sim)
    max_drop = max(max(drop_sim), min_drop + 10)

    for k in range(5):
        frac = k / 4.0
        py = int(p2_y1 - frac * (p2_y1 - p2_y0))
        draw.line([(x0, py), (x1, py)], fill=(215, 215, 215), width=1)
        kv = int(frac * max_kbps)
        dv = int(min_drop + frac * (max_drop - min_drop))
        draw.text((16, py - 6), f"{kv:4d} KB/s", fill=(21, 101, 192), font=f_small)
        draw.text((x1 + 6, py - 6), f"{dv:4d} drop", fill=(198, 40, 40), font=f_small)
    draw.rectangle([x0, p2_y0, x1, p2_y1], outline=(100, 100, 100), width=1)
    draw.text((x0, p2_y0 - 18), "Panel 2: NIC TX Throughput (KB/s) vs Cumulative Simulated Drops (tx_drop_sim)", fill=(30, 30, 30), font=f_sub)

    draw_polyline(tx_kbps, 0, max_kbps * 1.05, p2_y0, p2_y1, (21, 101, 192), width=3)
    draw_polyline(drop_sim, min_drop, max_drop * 1.02, p2_y0, p2_y1, (198, 40, 40), width=2)

    # Legend panel 2
    draw.line([(x1 - 290, p2_y0 - 11), (x1 - 274, p2_y0 - 11)], fill=(21, 101, 192), width=3)
    draw.text((x1 - 270, p2_y0 - 17), "TX KB/s", fill=(21, 101, 192), font=f_small)
    draw.line([(x1 - 190, p2_y0 - 11), (x1 - 174, p2_y0 - 11)], fill=(198, 40, 40), width=3)
    draw.text((x1 - 170, p2_y0 - 17), "tx_drop_sim (cumul.)", fill=(198, 40, 40), font=f_small)

    # X axis ticks
    steps = 8
    for s_i in range(steps + 1):
        tv = (t_max * s_i) / steps
        px = tx_px(tv)
        draw.line([(px, p2_y1), (px, p2_y1 + 5)], fill=(80, 80, 80), width=1)
        draw.text((px - 12, p2_y1 + 8), f"{tv:.1f}s", fill=(60, 60, 60), font=f_small)
    draw.text((W // 2 - 140, H - 22), "Elapsed Time (seconds, 300ms NETAUDIT_FAST polling)", fill=(50, 50, 50), font=f_sub)

    img.save(png_path)
    return True


def generate_plot(samples, png_path):
    if len(samples) < 2:
        return False
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        try:
            return _plot_with_pil(samples, png_path)
        except Exception as e:
            print(f"  [warn] khong the ve bieu do (thieu matplotlib & PIL): {e}", flush=True)
            return False

    t0 = samples[0]["ts_us"]
    ts = [(s["ts_us"] - t0) / 1e6 for s in samples]
    free = [s["mem"]["free"] for s in samples]
    min_free = [s["mem"]["min_free"] for s in samples]
    tx_rtx = [s["mem"]["tx"] + s["mem"]["rtx"] for s in samples]
    rx_ring = [s["mem"]["rx"] for s in samples]
    tx_kbps = [s["nic"]["tx_kbps"] for s in samples]
    drop_sim = [s["nic"]["tx_drop_sim"] for s in samples]
    loss_rate = [s["loss_rate"] for s in samples]

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(11, 7.2), sharex=True)
    fig.suptitle(
        "Week 7 (TV1) - Live 512 mbuf Pool & E1000 Telemetry (setloss 0% -> 10% -> 20% [8 Clients] -> 0%)",
        fontsize=12,
        fontweight="bold",
    )

    # To vung nen theo muc loss_rate dong
    def shade_loss(ax):
        loss_colors = {0: "#e8f5e9", 10: "#fff8e1", 20: "#ffebee"}
        start_i = 0
        for i in range(1, len(ts) + 1):
            if i == len(ts) or loss_rate[i] != loss_rate[start_i]:
                lr = loss_rate[start_i]
                col = loss_colors.get(lr, "#fce4ec")
                t_start = ts[start_i]
                t_end = ts[i - 1] if i == len(ts) else ts[i]
                ax.axvspan(t_start, t_end, color=col, alpha=0.55, zorder=0)
                start_i = i

    shade_loss(ax1)
    ax1.plot(ts, free, label="mbuf_free", color="#2e7d32", linewidth=2.0)
    ax1.plot(ts, min_free, label="min_free watermark", color="#6a1b9a", linestyle="--", linewidth=1.3)
    ax1.plot(ts, tx_rtx, label="TX + RTX mbufs", color="#d84315", linewidth=1.8)
    ax1.plot(ts, rx_ring, label="RX Ring (32 fixed)", color="#0277bd", linestyle=":", linewidth=1.4)
    ax1.axhline(480, color="#1b5e20", linestyle="-.", linewidth=0.9, alpha=0.6, label="Idle Baseline (480/512)")
    ax1.set_ylabel("mbuf Buffers (Pool = 512)")
    ax1.set_ylim(-10, 520)
    ax1.grid(True, linestyle="--", alpha=0.35)
    ax1.legend(loc="center right", fontsize=8.5, framealpha=0.9)

    # Nhan vung loss tren panel 1
    seen = []
    start_i = 0
    for i in range(1, len(ts) + 1):
        if i == len(ts) or loss_rate[i] != loss_rate[start_i]:
            lr = loss_rate[start_i]
            t_mid = 0.5 * (ts[start_i] + (ts[i - 1] if i == len(ts) else ts[i]))
            if (ts[i - 1] - ts[start_i]) >= 0.4:
                label_txt = f"Loss {lr}%"
                ax1.text(t_mid, 502, label_txt, ha="center", va="top", fontsize=8.5, fontweight="bold", color="#333333")
            seen.append(lr)
            start_i = i

    shade_loss(ax2)
    ax2.plot(ts, tx_kbps, label="NIC TX Throughput (KB/s)", color="#1565c0", linewidth=1.9)
    ax2.set_ylabel("TX Throughput (KB/s)", color="#1565c0")
    ax2.tick_params(axis="y", labelcolor="#1565c0")
    ax2.set_xlabel("Time (seconds, 300ms NETAUDIT_FAST polling)")
    ax2.grid(True, linestyle="--", alpha=0.35)

    ax2_r = ax2.twinx()
    ax2_r.plot(ts, drop_sim, label="Cumulative tx_drop_sim", color="#c62828", linewidth=1.8, linestyle="--")
    ax2_r.set_ylabel("Simulated Dropped Packets (tx_drop_sim)", color="#c62828")
    ax2_r.tick_params(axis="y", labelcolor="#c62828")

    lines1, labels1 = ax2.get_legend_handles_labels()
    lines2, labels2 = ax2_r.get_legend_handles_labels()
    ax2.legend(lines1 + lines2, labels1 + labels2, loc="upper left", fontsize=8.5, framealpha=0.9)

    plt.tight_layout()
    plt.savefig(png_path, dpi=150)
    plt.close(fig)
    return True


def main():
    ap = argparse.ArgumentParser(description="Test Week 7 TV1 L2/L3 telemetry & memaudit -w/-j")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=20080)
    ap.add_argument("--rst-port", type=int, default=None)
    ap.add_argument("--conns", type=int, default=8)
    ap.add_argument("--save-doc", action="store_true", help="Luu JSON & PNG vao doc/week_7/")
    args = ap.parse_args()

    rst_port = args.rst_port if args.rst_port is not None else args.port + 1
    out_dir = os.path.join(ROOT_DIR, "doc", "week_7") if args.save_doc else "/tmp/week7_tv1"
    os.makedirs(out_dir, exist_ok=True)

    ref_sha = sha256_file(os.path.join(ROOT_DIR, "user", "largefile.bin"))
    readme_sz = os.path.getsize(os.path.join(ROOT_DIR, "README"))
    base_url = f"http://{args.host}:{args.port}/"

    proc = start_qemu(boot_cmd=None, log_file=LOG_PATH, port=args.port, rst_port=rst_port)
    if proc is None:
        print(f"FAIL: cong {args.port} dang bi chiem")
        return 1

    try:
        # 1. Kiem tra memaudit -j luc boot
        print("1. Boot JSON audit (memaudit -j):", flush=True)
        out = send_cmd(proc, "memaudit -j", until=r'"rto_backoff_delta":\d+\}\}', timeout=6)
        boot_objs = extract_json_lines(out)
        if not boot_objs:
            print("FAIL: khong doc duoc JSON tu memaudit -j\n" + out)
            return 1
        b = boot_objs[-1]
        if (b["mem"]["total"] != 512 or b["mem"]["free"] != 480 or
                b["mem"]["rx"] != 32 or b["mem"]["accounted"] != 512 or
                b["mem"]["leaked"] != 0 or b["tcp"]["zombie"] != 0 or
                b["ts_us"] <= 0):
            print("FAIL: chi so boot khong dung:", b)
            return 1
        print(f"  PASS: total=512 free={b['mem']['free']} rx={b['mem']['rx']} "
              f"accounted={b['mem']['accounted']} leaked=0 ts_us={b['ts_us']}", flush=True)

        # Khoi dong httpd & chon BBR de tai on dinh o loss cao
        send_cmd(proc, "httpd &", until=r"httpd: port", timeout=6)
        time.sleep(0.8)
        send_cmd(proc, "setcc 1", until=r"cc|BBR|set", timeout=4)

        # 2. KPI Polling Overhead: so sanh tai 1 MB (loss 10%) TAT vs BAT polling 300ms
        print("2. KPI Polling Overhead (loss 10%, 1 MB, TAT vs BAT memaudit 300ms):", flush=True)
        send_cmd(proc, "setloss 10", until=r"set loss rate", timeout=5)

        code1, sz1, t_off = curl_download(base_url + "largefile.bin", timeout=45)
        if code1 != "200" or sz1 != FILE_SIZE or sha256_file(DL_PATH) != ref_sha:
            print(f"FAIL: tai baseline that bai (code={code1}, sz={sz1})")
            return 1

        # Bat memaudit -w -j -i 3 -n 20 ghi vao file trong xv6 (300ms/mau trong ~6s)
        send_cmd(proc, "memaudit -w -j -i 3 -n 20 > /w7_ovh.log &")
        time.sleep(0.3)
        code2, sz2, t_on = curl_download(base_url + "largefile.bin", timeout=45)
        if code2 != "200" or sz2 != FILE_SIZE or sha256_file(DL_PATH) != ref_sha:
            print(f"FAIL: tai khi bat polling that bai (code={code2}, sz={sz2})")
            return 1

        # Cho tien trinh memaudit -n 20 ket thuc (~6s tong cong)
        time.sleep(max(0.5, 6.8 - t_on))
        ovh_out = send_cmd(proc, "cat /w7_ovh.log; echo OVH_DONE", until=r"OVH_DONE", timeout=10)
        send_cmd(proc, "rm /w7_ovh.log")
        ovh_samples = extract_json_lines(ovh_out)
        if len(ovh_samples) < 15:
            print(f"FAIL: chi thu duoc {len(ovh_samples)}/20 mau trong pha overhead")
            return 1
        ovh_nombuf = max(s["nic"]["rx_nombuf"] for s in ovh_samples)
        if ovh_nombuf != 0:
            print(f"FAIL: polling 300ms gay rx_nombuf={ovh_nombuf} (>0)")
            return 1
        print(f"  PASS: khong polling={t_off:.2f}s | co polling 300ms={t_on:.2f}s | "
              f"samples={len(ovh_samples)}/20 | rx_nombuf=0", flush=True)

        # 3. Kich ban Demo mat goi dong: setloss 0 -> 10 -> 20 (8 clients) -> 0
        print(f"3. Kich ban mat goi dong (setloss 0 -> 10 -> 20 [{args.conns} clients] -> 0) + stream 300ms:", flush=True)
        send_cmd(proc, "setloss 0", until=r"set loss rate", timeout=5)
        # Xoa bang ARP truoc pha 3a de kich hoat va kiem chung bo dem arp_miss >= 1
        send_cmd(proc, "memaudit -f -j", until=r'"rto_backoff_delta":\d+\}\}', timeout=6)
        time.sleep(0.3)

        # Stream 32 mau (~9.6 giay) o chu ky 300ms
        send_cmd(proc, "memaudit -w -j -i 3 -n 32 > /w7_ts.log &")
        t_stream_start = time.time()
        time.sleep(0.5)

        # Pha 3a: loss 0% (1 MB)
        c, sz, dt0 = curl_download(base_url + "largefile.bin", timeout=30)
        if c != "200" or sz != FILE_SIZE or sha256_file(DL_PATH) != ref_sha:
            print(f"FAIL: pha 3a loss 0% that bai ({c}, {sz})")
            return 1
        print(f"  3a. loss 0%  (1 MB)      : OK ({dt0:.2f}s)", flush=True)
        time.sleep(0.6)

        # Pha 3b: loss 10% (1 MB)
        send_cmd(proc, "setloss 10", until=r"set loss rate", timeout=5)
        c, sz, dt10 = curl_download(base_url + "largefile.bin", timeout=45)
        if c != "200" or sz != FILE_SIZE or sha256_file(DL_PATH) != ref_sha:
            print(f"FAIL: pha 3b loss 10% that bai ({c}, {sz})")
            return 1
        print(f"  3b. loss 10% (1 MB)      : OK ({dt10:.2f}s)", flush=True)
        time.sleep(0.6)

        # Pha 3c: loss 20% (8 ket noi dong thoi: 4x 1MB + 4x README)
        send_cmd(proc, "setloss 20", until=r"set loss rate", timeout=5)
        procs = []
        t_c0 = time.time()
        for i in range(args.conns):
            path, exp = ("largefile.bin", FILE_SIZE) if i % 2 == 0 else ("README", readme_sz)
            p = subprocess.Popen(
                [
                    "curl", "-s", "-o", "/dev/null", "-m", "90",
                    "-w", "%{http_code} %{size_download}",
                    base_url + path,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            procs.append((p, path, exp))
        ok_conns = 0
        for p, path, exp in procs:
            pout, _ = p.communicate()
            fs = pout.strip().split()
            if len(fs) >= 2 and fs[0] == "200" and fs[1] == str(exp):
                ok_conns += 1
        dt20 = time.time() - t_c0
        if ok_conns != args.conns:
            print(f"FAIL: pha 3c loss 20% chi dat {ok_conns}/{args.conns} ket noi")
            return 1
        print(f"  3c. loss 20% ({args.conns} clients) : OK ({ok_conns}/{args.conns} trong {dt20:.2f}s)", flush=True)

        # Pha 3d: chuyen ve setloss 0 va cho hoan tat stream + thu hoi
        send_cmd(proc, "setloss 0", until=r"set loss rate", timeout=5)
        remain = max(1.0, 11.2 - (time.time() - t_stream_start))
        time.sleep(remain)

        ts_out = send_cmd(proc, "cat /w7_ts.log; echo TS_DONE", until=r"TS_DONE", timeout=15)
        send_cmd(proc, "rm /w7_ts.log")
        ts_samples = extract_json_lines(ts_out)
        if len(ts_samples) < 25:
            print(f"FAIL: chi thu duoc {len(ts_samples)}/32 mau time-series")
            return 1

        losses_seen = sorted(set(s["loss_rate"] for s in ts_samples))
        min_free_seen = min(s["mem"]["free"] for s in ts_samples)
        max_tx_rtx = max(s["mem"]["tx"] + s["mem"]["rtx"] for s in ts_samples)
        max_tx_kbps = max(s["nic"]["tx_kbps"] for s in ts_samples)
        max_rx_nombuf = max(s["nic"]["rx_nombuf"] for s in ts_samples)

        if 0 not in losses_seen or 10 not in losses_seen or 20 not in losses_seen:
            print(f"FAIL: chuoi telemetry khong ghi nhan du 0/10/20% loss: {losses_seen}")
            return 1
        if max_rx_nombuf != 0:
            print(f"FAIL: rx_nombuf={max_rx_nombuf} trong qua trinh stress")
            return 1

        # 4. Kiem tra thanh mau ANSI cua memaudit -w (-C -n 5)
        print("4. Live ANSI Watchdog (memaudit -w -C -n 5 -i 3):", flush=True)
        send_cmd(proc, "setloss 10", until=r"set loss rate", timeout=5)
        p_bg = subprocess.Popen(
            ["curl", "-s", "-o", "/dev/null", "-m", "30", base_url + "largefile.bin"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        ansi_out = send_cmd(proc, "memaudit -w -C -n 5 -i 3", until=r"Frame 5", timeout=10)
        p_bg.wait(timeout=30)
        send_cmd(proc, "setloss 0", until=r"set loss rate", timeout=5)

        required_tokens = [
            "\x1b[", "[memaudit -w]", "Accounted:", "Min Free:", "LEAK:",
            "FREE  ", "RX_RNG", "TX/RTX", "OOO   ", "ARP   ",
            "NIC  :", "DROP :", "L3/4 :", "TCP  :",
        ]
        missing = [tok for tok in required_tokens if tok not in ansi_out]
        if missing:
            print(f"FAIL: thieu thanh phan ANSI trong memaudit -w: {missing}")
            return 1
        print("  PASS: memaudit -w hien thi day du mau ANSI, thanh 512 mbuf & L2/L3 telemetry", flush=True)

        # 5. Bien ban cuoi chot Zero-Leak (memaudit -f -q 60 -j)
        print("5. Kiem toan cuoi Zero-Leak (memaudit -f -q 60 -j):", flush=True)
        final_out = send_cmd(proc, "memaudit -f -q 60 -j", until=r'"rto_backoff_delta":\d+\}\}', timeout=65)
        final_objs = extract_json_lines(final_out)
        if not final_objs:
            print("FAIL: khong doc duoc bien ban cuoi JSON\n" + final_out)
            return 1
        fobj = final_objs[-1]
        if (fobj["mem"]["free"] != 480 or fobj["mem"]["walk"] != 480 or
                fobj["mem"]["accounted"] != 512 or fobj["mem"]["leaked"] != 0 or
                fobj["tcp"]["zombie"] != 0 or fobj["nic"]["rx_nombuf"] != 0):
            print("FAIL: bien ban cuoi khong dat zero-leak:", fobj)
            return 1
        if (fobj["nic"]["tx_bytes"] < 5 * FILE_SIZE or fobj["nic"]["rx_bytes"] <= 0 or
                fobj["nic"]["tx_drop_sim"] <= 0 or fobj["nic"]["rx_peak"] < 1 or
                fobj["nic"]["tx_peak"] < 1 or fobj["arp"]["resolve"] <= 0 or
                fobj["arp"]["miss"] < 1):
            print("FAIL: bo dem telemetry L2/L3 chua day du:", fobj)
            return 1

        # Kiem tra kernel dump memaudit -k & panic
        k_out = send_cmd(proc, "memaudit -k", until=r"\[memaudit\] accounted=512/512 leaked=0", timeout=6)
        if "[memaudit] telemetry:" not in k_out:
            print("FAIL: memaudit -k khong in dong telemetry")
            return 1

        full_log = read_log()
        if re.search(r"panic", full_log):
            print("FAIL: phat hien kernel panic trong log")
            return 1
        if "[mbuf] BUG double free" in full_log:
            print("FAIL: phat hien double free mbuf")
            return 1

        # Luu JSON & ve bieu do
        ts_json_path = os.path.join(out_dir, "memaudit_timeseries.json")
        with open(ts_json_path, "w", encoding="utf-8") as jf:
            json.dump({
                "overhead": {
                    "download_no_poll_s": round(t_off, 3),
                    "download_poll_300ms_s": round(t_on, 3),
                    "rx_nombuf": ovh_nombuf,
                    "samples_collected": len(ovh_samples),
                },
                "final_audit": fobj,
                "samples": ts_samples,
            }, jf, indent=2)

        png_path = os.path.join(out_dir, "mbuf_telemetry_loss_trigger.png")
        plotted = generate_plot(ts_samples, png_path)

        print(f"  PASS: free={fobj['mem']['free']}/512 walk={fobj['mem']['walk']} "
              f"accounted={fobj['mem']['accounted']}/512 leaked=0 zombie=0", flush=True)
        print(f"        tx_bytes={fobj['nic']['tx_bytes']} rx_bytes={fobj['nic']['rx_bytes']} "
              f"tx_drop_sim={fobj['nic']['tx_drop_sim']} rx_peak={fobj['nic']['rx_peak']}/32 "
              f"tx_peak={fobj['nic']['tx_peak']}/32", flush=True)
        print(f"        arp_res={fobj['arp']['resolve']} arp_miss={fobj['arp']['miss']} "
              f"rto_backoff={fobj['tcp']['rto_backoff']} min_free_seen={min_free_seen} "
              f"max_tx_rtx={max_tx_rtx} peak_tx_kbps={max_tx_kbps}", flush=True)
        print(f"  Artifacts: {ts_json_path}" + (f", {png_path}" if plotted else ""), flush=True)
        print("\nALL WEEK 7 TV1 TELEMETRY TESTS PASSED")
        return 0
    finally:
        stop_qemu(proc)


if __name__ == "__main__":
    sys.exit(main())
