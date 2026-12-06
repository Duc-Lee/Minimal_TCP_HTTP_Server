#!/usr/bin/env bash
# demo 2: so sanh hieu nang tcp reno va google bbr khi tai file 1mb duoi mat goi

set -e

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

PORT="${PORT:-20182}"
RST_PORT=$((PORT + 1))
LOSS_RATE="10"
NO_OPEN=0
while [ $# -gt 0 ]; do
  case "$1" in
    --no-open) NO_OPEN=1 ;;
    *) LOSS_RATE="$1" ;;
  esac
  shift
done
if [ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
  NO_OPEN=1
fi
TMP_DIR="$(mktemp -d /tmp/xv6_demo2.XXXXXX)"
FIFO="$TMP_DIR/qemu.in"
LOG="$TMP_DIR/qemu.log"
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

wait_log() {
  local pat="$1"
  local timeout_s="$2"
  local elapsed=0
  while [ "$elapsed" -lt $((timeout_s * 5)) ]; do
    if grep -Eq "$pat" "$LOG" 2>/dev/null; then
      return 0
    fi
    sleep 0.2
    elapsed=$((elapsed + 1))
  done
  return 1
}

echo "=== DEMO 2: SO SANH TCP RENO VS GOOGLE BBR (MAT GOI ${LOSS_RATE}%, FILE 1 MB) ==="

mkfifo "$FIFO"
exec 3<>"$FIFO"

qemu-system-riscv64 \
  -machine virt -bios none -kernel kernel/kernel -m 128M -smp 3 -nographic \
  -global virtio-mmio.force-legacy=false \
  -drive file=fs.img,if=none,format=raw,id=x0 \
  -device virtio-blk-device,drive=x0,bus=virtio-mmio-bus.0 \
  -netdev "user,id=net0,hostfwd=tcp::${PORT}-:80,hostfwd=tcp::${RST_PORT}-:81" \
  -device e1000,netdev=net0,bus=pcie.0 \
  <"$FIFO" >"$LOG" 2>&1 &
QEMU_PID=$!

if ! wait_log "init: starting sh" 15; then
  echo "loi: khong khoi dong duoc xv6 tren cong $PORT"
  exit 1
fi

echo "httpd &" >&3
wait_log "httpd: port 80" 8
echo "setloss ${LOSS_RATE}" >&3
sleep 0.5
echo "-> Live Web Dashboard: http://127.0.0.1:${PORT}/ (API: /api/metrics)"

SRC_SHA=$(sha256sum user/largefile.bin | awk '{print $1}')

run_download() {
  local cc_id="$1"
  local out_file="$2"
  echo "setcc ${cc_id}" >&3
  sleep 0.4
  curl -s -S -o "$out_file" -m 90 \
    -w "%{http_code} %{size_download} %{time_total} %{speed_download}" \
    "http://127.0.0.1:${PORT}/largefile.bin"
}

echo "-> [1/2] dang tai 1 MB voi TCP Reno (setcc 0, loss ${LOSS_RATE}%)..."
RENO_OUT=$(run_download 0 "$TMP_DIR/reno.bin")
RENO_CODE=$(echo "$RENO_OUT" | awk '{print $1}')
RENO_SIZE=$(echo "$RENO_OUT" | awk '{print $2}')
RENO_TIME=$(echo "$RENO_OUT" | awk '{printf "%.2f", $3}')
RENO_KBPS=$(echo "$RENO_OUT" | awk '{printf "%.1f", $4 / 1024}')
RENO_SHA=$(sha256sum "$TMP_DIR/reno.bin" | awk '{print $1}')
curl -s -S -m 10 "http://127.0.0.1:${PORT}/api/events?n=256" -o "$TMP_DIR/reno_raw.json" || true

sleep 0.6

echo "-> [2/2] dang tai 1 MB voi Google BBR (setcc 1, loss ${LOSS_RATE}%)..."
BBR_OUT=$(run_download 1 "$TMP_DIR/bbr.bin")
BBR_CODE=$(echo "$BBR_OUT" | awk '{print $1}')
BBR_SIZE=$(echo "$BBR_OUT" | awk '{print $2}')
BBR_TIME=$(echo "$BBR_OUT" | awk '{printf "%.2f", $3}')
BBR_KBPS=$(echo "$BBR_OUT" | awk '{printf "%.1f", $4 / 1024}')
BBR_SHA=$(sha256sum "$TMP_DIR/bbr.bin" | awk '{print $1}')
curl -s -S -m 10 "http://127.0.0.1:${PORT}/api/events?n=256" -o "$TMP_DIR/bbr_raw.json" || true

if [ "$RENO_CODE" != "200" ] || [ "$RENO_SIZE" != "1048576" ] || [ "$RENO_SHA" != "$SRC_SHA" ]; then
  echo "loi: luot tai TCP Reno khong hop le"
  exit 1
fi
if [ "$BBR_CODE" != "200" ] || [ "$BBR_SIZE" != "1048576" ] || [ "$BBR_SHA" != "$SRC_SHA" ]; then
  echo "loi: luot tai Google BBR khong hop le"
  exit 1
fi

SPEEDUP=$(awk -v r="$RENO_TIME" -v b="$BBR_TIME" 'BEGIN { if (b > 0) printf "%.2f", r / b; else print "0.00" }')

echo ""
echo "bang so sanh ket qua thuc nghiem (1,048,576 bytes, loss ${LOSS_RATE}%):"
echo "--------------------------------------------------------------------"
printf "%-22s | %-12s | %-14s | %-10s\n" "Thuat toan" "Thoi gian" "Thong luong" "SHA-256"
echo "--------------------------------------------------------------------"
printf "%-22s | %-12s | %-14s | %-10s\n" "TCP Reno (RFC 5681)" "${RENO_TIME} s" "${RENO_KBPS} KB/s" "KHOP 100%"
printf "%-22s | %-12s | %-14s | %-10s\n" "Google BBR (4-Phase)" "${BBR_TIME} s" "${BBR_KBPS} KB/s" "KHOP 100%"
echo "--------------------------------------------------------------------"
echo "he so tang toc (BBR so voi Reno): ${SPEEDUP}x"

# loc su kien cwnd cua tung thuat toan va ve bieu do so sanh
RENO_EV_JSON="$TMP_DIR/reno_events.json"
BBR_EV_JSON="$TMP_DIR/bbr_events.json"
CHART_PNG="/tmp/demo2_reno_vs_bbr.png"
REPORT_HTML="/tmp/demo2_report.html"

if python3 - "$TMP_DIR/reno_raw.json" "$TMP_DIR/bbr_raw.json" "$RENO_EV_JSON" "$BBR_EV_JSON" <<'PY'
import json, sys
for src, dst, target_cc in [(sys.argv[1], sys.argv[3], "RENO"), (sys.argv[2], sys.argv[4], "BBR")]:
    try:
        data = json.load(open(src))
    except Exception:
        sys.exit(1)
    evs = [e for e in data.get("events", []) if e.get("cc") == target_cc]
    if not evs:
        sys.exit(1)
    data["events"] = evs
    json.dump(data, open(dst, "w"))
PY
then
  python3 scripts/plot_cwnd.py \
    --compare "TCP Reno (Loss ${LOSS_RATE}%):${RENO_EV_JSON}" "Google BBR (Loss ${LOSS_RATE}%):${BBR_EV_JSON}" \
    -o "$CHART_PNG" --html "$REPORT_HTML" --no-open \
    --title "So sanh cwnd: TCP Reno vs Google BBR (Loss ${LOSS_RATE}%)"
  echo "bieu do so sanh: $CHART_PNG"
  echo "bao cao html   : $REPORT_HTML"
  if [ "$NO_OPEN" -eq 0 ] && command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$REPORT_HTML" >/dev/null 2>&1 &
  fi
fi

echo "ket luan: PASS"
