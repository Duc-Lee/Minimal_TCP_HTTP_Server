#!/usr/bin/env bash
# demo 3: do chu ky cpu (rdcycle) giua read/write truyen thong va zero-copy sys_sendfile

set -e

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

BASE_PORT="${PORT:-20184}"
ROUNDS="3"
NO_OPEN=0
while [ $# -gt 0 ]; do
  case "$1" in
    --no-open) NO_OPEN=1 ;;
    *) ROUNDS="$1" ;;
  esac
  shift
done
if [ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
  NO_OPEN=1
fi
TMP_DIR="$(mktemp -d /tmp/xv6_demo3.XXXXXX)"
QEMU_PID=""

cleanup() {
  exec 3>&- 2>/dev/null || true
  if [ -n "$QEMU_PID" ] && kill -0 "$QEMU_PID" 2>/dev/null; then
    kill "$QEMU_PID" 2>/dev/null || true
    wait "$QEMU_PID" 2>/dev/null || true
  fi
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

if [ ! -f kernel/kernel ] || [ ! -f fs.img ]; then
  echo "dang bien dich kernel va fs.img..."
  make -j4 >/dev/null && make fs.img >/dev/null
fi

SRC_SHA=$(sha256sum user/largefile.bin | awk '{print $1}')

measure_mode() {
  local label="$1"
  local httpd_flags="$2"
  local port="$3"
  local rst_port=$((port + 1))
  local fifo="$TMP_DIR/in_${port}"
  local log="$TMP_DIR/log_${port}"
  local dl="$TMP_DIR/dl_${port}.bin"

  mkfifo "$fifo"
  exec 3<>"$fifo"

  qemu-system-riscv64 \
    -machine virt -bios none -kernel kernel/kernel -m 128M -smp 3 -nographic \
    -global virtio-mmio.force-legacy=false \
    -drive file=fs.img,if=none,format=raw,id=x0 \
    -device virtio-blk-device,drive=x0,bus=virtio-mmio-bus.0 \
    -netdev "user,id=net0,hostfwd=tcp::${port}-:80,hostfwd=tcp::${rst_port}-:81" \
    -device e1000,netdev=net0,bus=pcie.0 \
    <"$fifo" >"$log" 2>&1 &
  QEMU_PID=$!

  local elapsed=0
  while [ "$elapsed" -lt 75 ]; do
    if grep -q "init: starting sh" "$log" 2>/dev/null; then
      break
    fi
    sleep 0.2
    elapsed=$((elapsed + 1))
  done

  echo "httpd ${httpd_flags} &" >&3
  elapsed=0
  while [ "$elapsed" -lt 40 ]; do
    if grep -q "httpd: port 80" "$log" 2>/dev/null; then
      break
    fi
    sleep 0.2
    elapsed=$((elapsed + 1))
  done
  sleep 0.4
  echo "  -> Live Web Dashboard ($label): http://127.0.0.1:${port}/" >&2

  # lam nong arp truoc khi do
  curl -s -S -o /dev/null -m 30 "http://127.0.0.1:${port}/README"
  sleep 0.2

  local log_lines_before
  log_lines_before=$(wc -l < "$log")

  local sum_time="0"
  local i=1
  while [ "$i" -le "$ROUNDS" ]; do
    local out
    out=$(curl -s -S -o "$dl" -m 60 -w "%{http_code} %{size_download} %{time_total}" \
      "http://127.0.0.1:${port}/largefile.bin")
    local code size t
    code=$(echo "$out" | awk '{print $1}')
    size=$(echo "$out" | awk '{print $2}')
    t=$(echo "$out" | awk '{print $3}')
    local sha
    sha=$(sha256sum "$dl" | awk '{print $1}')
    if [ "$code" != "200" ] || [ "$size" != "1048576" ] || [ "$sha" != "$SRC_SHA" ]; then
      echo "loi: tai file that bai o che do $label (lan $i)" >&2
      exit 1
    fi
    sum_time=$(awk -v a="$sum_time" -v b="$t" 'BEGIN { printf "%.6f", a + b }')
    sleep 0.3
    i=$((i + 1))
  done

  sleep 0.3
  exec 3>&-
  kill "$QEMU_PID" 2>/dev/null || true
  wait "$QEMU_PID" 2>/dev/null || true
  QEMU_PID=""

  local avg_cyc syscalls avg_time
  avg_cyc=$(tail -n +"$((log_lines_before + 1))" "$log" | grep "\[bench\]" | grep "file=largefile.bin" | \
    awk -F'cycles=' '{ sum += $2; n++ } END { if (n > 0) printf "%.0f", sum / n; else print 0 }')
  syscalls=$(tail -n +"$((log_lines_before + 1))" "$log" | grep "\[bench\]" | grep "file=largefile.bin" | tail -n 1 | \
    sed -E 's/.*syscalls=([0-9]+).*/\1/')
  avg_time=$(awk -v s="$sum_time" -v r="$ROUNDS" 'BEGIN { printf "%.2f", s / r }')

  echo "${avg_cyc} ${syscalls} ${avg_time}"
}

echo "=== DEMO 3: BENCHMARK ZERO-COPY SENDFILE VS READ/WRITE (${ROUNDS} LUOT x 1 MB) ==="

echo "-> [1/2] do phuong phap truyen thong read() + write() (sector 512 B)..."
RW_RES=$(measure_mode "readwrite" "-r -b" "$BASE_PORT")
RW_CYC=$(echo "$RW_RES" | awk '{print $1}')
RW_SYS=$(echo "$RW_RES" | awk '{print $2}')
RW_TIME=$(echo "$RW_RES" | awk '{print $3}')

echo "-> [2/2] do phuong phap zero-copy sys_sendfile..."
SF_RES=$(measure_mode "sendfile" "-b" $((BASE_PORT + 2)))
SF_CYC=$(echo "$SF_RES" | awk '{print $1}')
SF_SYS=$(echo "$SF_RES" | awk '{print $2}')
SF_TIME=$(echo "$SF_RES" | awk '{print $3}')

RW_MCYC=$(awk -v c="$RW_CYC" 'BEGIN { printf "%.2f", c / 1000000.0 }')
SF_MCYC=$(awk -v c="$SF_CYC" 'BEGIN { printf "%.2f", c / 1000000.0 }')
SAVED_PCT=$(awk -v r="$RW_CYC" -v s="$SF_CYC" 'BEGIN { if (r > 0) printf "%.1f", (r - s) * 100.0 / r; else print "0.0" }')

echo ""
echo "bang doi chieu chi phi cpu trung binh cho 1 MB (largefile.bin):"
echo "----------------------------------------------------------------------------"
printf "%-24s | %-18s | %-11s | %-9s | %-6s\n" "Phuong phap" "Chu ky CPU (M)" "So syscall" "Thoi gian" "SHA256"
echo "----------------------------------------------------------------------------"
printf "%-24s | %-18s | %-11s | %-9s | %-6s\n" "read() + write() (512B)" "${RW_MCYC} M cycles" "${RW_SYS}" "${RW_TIME} s" "KHOP"
printf "%-24s | %-18s | %-11s | %-9s | %-6s\n" "Zero-Copy sys_sendfile" "${SF_MCYC} M cycles" "${SF_SYS}" "${SF_TIME} s" "KHOP"
echo "----------------------------------------------------------------------------"
echo "tai nguyen cpu tiet kiem duoc: ${SAVED_PCT}% (loai bo sao chep qua user-space)"

# ve bieu do ASCII va PNG so sanh chi phi CPU
echo ""
python3 - "$RW_MCYC" "$SF_MCYC" "$RW_SYS" "$SF_SYS" "$SAVED_PCT" "$NO_OPEN" <<'PY'
import shutil, subprocess, sys

rw_m = float(sys.argv[1])
sf_m = float(sys.argv[2])
rw_sys = int(sys.argv[3] or 0)
sf_sys = int(sys.argv[4] or 0)
saved = sys.argv[5]
no_open = int(sys.argv[6])

mx = max(rw_m, sf_m, 1.0)
rw_bar = "#" * max(1, int(round(36 * rw_m / mx)))
sf_bar = "#" * max(1, int(round(36 * sf_m / mx)))
print("bieu do truc quan chu ky CPU (thap hon la tot hon):")
print(f"  read()+write() : [{rw_bar:<36}] {rw_m:.2f} M cycles ({rw_sys} syscalls)")
print(f"  sys_sendfile() : [{sf_bar:<36}] {sf_m:.2f} M cycles ({sf_sys} syscalls)  [-{saved}%]")

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    sys.exit(0)

out_png = "/tmp/demo3_sendfile_chart.png"
W, H = 760, 320
img = Image.new("RGB", (W, H), (248, 250, 252))
draw = ImageDraw.Draw(img)
draw.rectangle([16, 16, W - 16, H - 16], fill=(255, 255, 255), outline=(203, 213, 225), width=2)
draw.text((34, 30), f"Zero-Copy sys_sendfile vs read()/write() - 1 MB ({saved}% CPU Saved)", fill=(15, 23, 42))

bar_x0, bar_w_max = 220, 440
rows = [
    (f"read() + write()\n({rw_sys} syscalls)", rw_m, (234, 88, 12)),
    (f"Zero-Copy sendfile\n({sf_sys} syscalls)", sf_m, (22, 163, 74)),
]
for idx, (lbl, val, col) in enumerate(rows):
    y = 95 + idx * 85
    draw.text((34, y + 8), lbl, fill=(30, 41, 59))
    bw = max(12, int(bar_w_max * val / mx))
    draw.rectangle([bar_x0, y + 6, bar_x0 + bw, y + 46], fill=col)
    draw.text((bar_x0 + bw + 12, y + 18), f"{val:.2f} M cycles", fill=(15, 23, 42))

draw.text((34, H - 48), f"Ket qua: Zero-Copy giam {saved}% chu ky CPU rdcycle() tren RISC-V", fill=(22, 163, 74))
img.save(out_png)
print(f"bieu do PNG: {out_png}")

if not no_open and shutil.which("xdg-open"):
    subprocess.Popen(["xdg-open", out_png], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
PY

echo "ket luan: PASS"
