#!/usr/bin/env bash
# demo 2: so sanh hieu nang tcp reno va google bbr khi tai file 1mb duoi mat goi

set -e

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

PORT="${PORT:-20182}"
RST_PORT=$((PORT + 1))
LOSS_RATE="${1:-10}"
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

sleep 0.6

echo "-> [2/2] dang tai 1 MB voi Google BBR (setcc 1, loss ${LOSS_RATE}%)..."
BBR_OUT=$(run_download 1 "$TMP_DIR/bbr.bin")
BBR_CODE=$(echo "$BBR_OUT" | awk '{print $1}')
BBR_SIZE=$(echo "$BBR_OUT" | awk '{print $2}')
BBR_TIME=$(echo "$BBR_OUT" | awk '{printf "%.2f", $3}')
BBR_KBPS=$(echo "$BBR_OUT" | awk '{printf "%.1f", $4 / 1024}')
BBR_SHA=$(sha256sum "$TMP_DIR/bbr.bin" | awk '{print $1}')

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
echo "ket luan: PASS"
