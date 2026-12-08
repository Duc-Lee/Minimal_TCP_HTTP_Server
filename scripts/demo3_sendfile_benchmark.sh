#!/usr/bin/env bash
# Demo 3: Do chu ky CPU (rdcycle) giua read/write truyen thong va zero-copy sys_sendfile.

set -euo pipefail

# shellcheck source=scripts/common.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/common.sh"
cd "$PROJECT_ROOT"

BASE_PORT="${PORT:-20184}"
ROUNDS="3"
NO_OPEN=0
CHART_PNG="${CHART_PNG:-$ARTIFACTS_DIR/demo3_sendfile_chart.png}"

usage() {
  echo "Usage: $0 [--no-open] [-o|--output CHART_PNG] [rounds]"
  echo "  PORT env var overrides base host TCP port (default: 20184)."
  echo "  OUT_DIR env var overrides default output directory (default: artifacts/)."
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-open) NO_OPEN=1 ;;
    -o|--output)
      [[ $# -ge 2 ]] || { echo "loi: thieu duong dan sau $1" >&2; exit 1; }
      CHART_PNG="$2"
      shift
      ;;
    -h|--help) usage; exit 0 ;;
    *) ROUNDS="$1" ;;
  esac
  shift
done

require_cmds qemu-system-riscv64 curl sha256sum awk python3
ensure_build 1
setup_workdir xv6_demo3

expected_sha=$(sha256sum "$PROJECT_ROOT/user/largefile.bin" | awk '{print $1}')

mode_cycles="0"
mode_syscalls="0"
mode_sec="0.00"

bench_mode() {
  local mode_name="$1"
  local httpd_flags="$2"
  local port="$3"
  local fifo="$WORKDIR/in_${port}"
  local log_file="$WORKDIR/log_${port}"
  local download_path="$WORKDIR/dl_${port}.bin"

  start_xv6 "$port" "$fifo" "$log_file"
  start_httpd "$log_file" "$httpd_flags"

  # Lam nong ARP truoc khi do
  fetch_url -o /dev/null -m 30 "http://127.0.0.1:${port}/README"
  sleep 0.2

  local lines_before
  lines_before=$(wc -l < "$log_file")

  local total_sec="0"
  local round=1
  while [[ "$round" -le "$ROUNDS" ]]; do
    local stats code size elapsed sha
    stats=$(fetch_url -o "$download_path" -m 60 -w "%{http_code} %{size_download} %{time_total}" \
      "http://127.0.0.1:${port}/largefile.bin")
    code=$(awk '{print $1}' <<<"$stats")
    size=$(awk '{print $2}' <<<"$stats")
    elapsed=$(awk '{print $3}' <<<"$stats")
    sha=$(sha256sum "$download_path" | awk '{print $1}')
    if [[ "$code" != "200" || "$size" != "1048576" || "$sha" != "$expected_sha" ]]; then
      echo "loi: tai file that bai o che do $mode_name (lan $round, code=$code size=$size)" >&2
      exit 1
    fi
    total_sec=$(awk -v a="$total_sec" -v b="$elapsed" 'BEGIN { printf "%.6f", a + b }')
    sleep 0.3
    round=$((round + 1))
  done

  sleep 0.3
  stop_qemu

  local parsed
  parsed=$(python3 - "$log_file" "$lines_before" <<'PY'
import re
import sys

log_path = sys.argv[1]
skip_lines = int(sys.argv[2])
bench_re = re.compile(r"\[bench\].*file=largefile\.bin.*syscalls=(\d+)\s+cycles=(\d+)")

samples = []
syscalls = 0
with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
    for line in f.read().splitlines()[skip_lines:]:
        match = bench_re.search(line)
        if match:
            syscalls = int(match.group(1))
            samples.append(int(match.group(2)))

if not samples:
    sys.exit(1)
print(f"{round(sum(samples) / len(samples))} {syscalls}")
PY
  ) || {
    echo "loi: khong doc duoc dong [bench] cho che do $mode_name" >&2
    tail -n 30 "$log_file" >&2 || true
    exit 1
  }

  mode_cycles=$(awk '{print $1}' <<<"$parsed")
  mode_syscalls=$(awk '{print $2}' <<<"$parsed")
  mode_sec=$(awk -v s="$total_sec" -v r="$ROUNDS" 'BEGIN { printf "%.2f", s / r }')
}

echo "=== DEMO 3: BENCHMARK ZERO-COPY SENDFILE VS READ/WRITE (${ROUNDS} LUOT x 1 MB) ==="

echo "-> [1/2] do phuong phap truyen thong read() + write() (sector 512 B)..."
bench_mode "readwrite" "-r -b" "$BASE_PORT"
rw_cycles="$mode_cycles"
rw_syscalls="$mode_syscalls"
rw_sec="$mode_sec"

echo "-> [2/2] do phuong phap zero-copy sys_sendfile..."
bench_mode "sendfile" "-b" $((BASE_PORT + 2))
sf_cycles="$mode_cycles"
sf_syscalls="$mode_syscalls"
sf_sec="$mode_sec"

rw_mcycles=$(awk -v c="$rw_cycles" 'BEGIN { printf "%.2f", c / 1000000.0 }')
sf_mcycles=$(awk -v c="$sf_cycles" 'BEGIN { printf "%.2f", c / 1000000.0 }')
saved_pct=$(awk -v r="$rw_cycles" -v s="$sf_cycles" 'BEGIN { if (r > 0) printf "%.1f", (r - s) * 100.0 / r; else print "0.0" }')

echo ""
echo "bang doi chieu chi phi cpu trung binh cho 1 MB (largefile.bin):"
echo "----------------------------------------------------------------------------"
printf "%-24s | %-18s | %-11s | %-9s | %-6s\n" "Phuong phap" "Chu ky CPU (M)" "So syscall" "Thoi gian" "SHA256"
echo "----------------------------------------------------------------------------"
printf "%-24s | %-18s | %-11s | %-9s | %-6s\n" "read() + write() (512B)" "${rw_mcycles} M cycles" "${rw_syscalls}" "${rw_sec} s" "KHOP"
printf "%-24s | %-18s | %-11s | %-9s | %-6s\n" "Zero-Copy sys_sendfile" "${sf_mcycles} M cycles" "${sf_syscalls}" "${sf_sec} s" "KHOP"
echo "----------------------------------------------------------------------------"
echo "tai nguyen cpu tiet kiem duoc: ${saved_pct}% (loai bo sao chep qua user-space)"

open_gui=0
if can_open_gui "$NO_OPEN"; then
  open_gui=1
fi

echo ""
python3 - "$rw_mcycles" "$sf_mcycles" "$rw_syscalls" "$sf_syscalls" "$saved_pct" "$CHART_PNG" "$open_gui" "$PROJECT_ROOT" <<'PY'
from pathlib import Path
import sys

rw_mcycles = float(sys.argv[1])
sf_mcycles = float(sys.argv[2])
rw_syscalls = int(sys.argv[3])
sf_syscalls = int(sys.argv[4])
saved_pct = sys.argv[5]
chart_path = Path(sys.argv[6])
open_gui = int(sys.argv[7])
project_root = sys.argv[8]

max_mcycles = max(rw_mcycles, sf_mcycles, 1.0)
rw_bar = "#" * max(1, int(round(36 * rw_mcycles / max_mcycles)))
sf_bar = "#" * max(1, int(round(36 * sf_mcycles / max_mcycles)))
print("bieu do truc quan chu ky CPU (thap hon la tot hon):")
print(f"  read()+write() : [{rw_bar:<36}] {rw_mcycles:.2f} M cycles ({rw_syscalls} syscalls)")
print(f"  sys_sendfile() : [{sf_bar:<36}] {sf_mcycles:.2f} M cycles ({sf_syscalls} syscalls)  [-{saved_pct}%]")

try:
    from PIL import Image, ImageDraw
except ImportError:
    sys.exit(0)

sys.path.insert(0, project_root)
from scripts.plot_cwnd import load_fonts, open_image_viewer

title_font, label_font, tick_font = load_fonts()

width, height = 820, 340
img = Image.new("RGB", (width, height), (248, 250, 252))
draw = ImageDraw.Draw(img)
draw.rectangle([16, 16, width - 16, height - 16], fill=(255, 255, 255), outline=(203, 213, 225), width=2)
draw.text(
    (34, 30),
    f"Zero-Copy sys_sendfile vs read()/write() - 1 MB ({saved_pct}% CPU Saved)",
    fill=(15, 23, 42),
    font=title_font,
)

bar_left, bar_max_width = 240, 400
rows = [
    (f"read() + write()\n({rw_syscalls} syscalls)", rw_mcycles, (234, 88, 12)),
    (f"Zero-Copy sendfile\n({sf_syscalls} syscalls)", sf_mcycles, (22, 163, 74)),
]
for idx, (label, value, color) in enumerate(rows):
    y = 100 + idx * 90
    draw.text((34, y + 6), label, fill=(30, 41, 59), font=label_font)
    bar_width = max(12, int(bar_max_width * value / max_mcycles))
    draw.rectangle([bar_left, y + 6, bar_left + bar_width, y + 48], fill=color)
    draw.text((bar_left + bar_width + 12, y + 18), f"{value:.2f} M cycles", fill=(15, 23, 42), font=label_font)

draw.text(
    (34, height - 48),
    f"Ket qua: Zero-Copy giam {saved_pct}% chu ky CPU rdcycle() tren RISC-V",
    fill=(22, 163, 74),
    font=tick_font,
)
chart_path.parent.mkdir(parents=True, exist_ok=True)
img.save(chart_path)
print(f"bieu do PNG: {chart_path}")

if open_gui:
    open_image_viewer(str(chart_path))
PY

echo "ket luan: PASS"
