#!/usr/bin/env bash
# demo 1: tai file 1mb that tren dia duoi dieu kien mat goi 10% va doi chieu sha-256

set -e

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

PORT="${PORT:-20180}"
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
TMP_DIR="$(mktemp -d /tmp/xv6_demo1.XXXXXX)"
FIFO="$TMP_DIR/qemu.in"
LOG="$TMP_DIR/qemu.log"
DL_FILE="$TMP_DIR/largefile_dl.bin"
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

echo "=== DEMO 1: TAI FILE 1 MB DUOI MAT GOI ${LOSS_RATE}% & KIEM CHUNG SHA-256 ==="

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
  cat "$LOG"
  exit 1
fi

echo "setloss ${LOSS_RATE}" >&3
wait_log "set loss rate" 5 || true
echo "httpd &" >&3
if ! wait_log "httpd: port 80" 8; then
  echo "loi: httpd khong khoi dong duoc"
  cat "$LOG"
  exit 1
fi
sleep 0.5

echo "-> Live Web Dashboard: http://127.0.0.1:${PORT}/ (API: /api/metrics)"
echo "-> cau hinh e1000 packet loss = ${LOSS_RATE}%, bat dau tai largefile.bin (1,048,576 bytes)..."
CURL_OUT=$(curl -s -S -o "$DL_FILE" -m 90 \
  -w "%{http_code} %{size_download} %{time_total} %{speed_download}" \
  "http://127.0.0.1:${PORT}/largefile.bin")

HTTP_CODE=$(echo "$CURL_OUT" | awk '{print $1}')
DL_SIZE=$(echo "$CURL_OUT" | awk '{print $2}')
DL_TIME=$(echo "$CURL_OUT" | awk '{printf "%.2f", $3}')
DL_KBPS=$(echo "$CURL_OUT" | awk '{printf "%.1f", $4 / 1024}')

SRC_SHA=$(sha256sum user/largefile.bin | awk '{print $1}')
DL_SHA=$(sha256sum "$DL_FILE" | awk '{print $1}')

echo ""
echo "ket qua truyen tai:"
echo "  ma phan hoi http : $HTTP_CODE"
echo "  dung luong nhan  : $DL_SIZE / 1048576 bytes"
echo "  thoi gian tai    : ${DL_TIME} s (${DL_KBPS} KB/s)"
echo "  sha256 file goc  : $SRC_SHA"
echo "  sha256 file tai  : $DL_SHA"

if [ "$HTTP_CODE" != "200" ] || [ "$DL_SIZE" != "1048576" ] || [ "$SRC_SHA" != "$DL_SHA" ]; then
  echo "ket luan: FAIL (du lieu khong toan ven)"
  exit 1
fi

echo "setloss 0" >&3
METRICS_JSON="$TMP_DIR/metrics.json"
curl -s -S -m 10 "http://127.0.0.1:${PORT}/api/metrics" -o "$METRICS_JSON" || true
if [ -s "$METRICS_JSON" ]; then
  echo ""
  echo "telemetry live (/api/metrics):"
  python3 - "$METRICS_JSON" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
m, n, f = d.get("mem", {}), d.get("nic", {}), d.get("fsm", {})
print(f"  cc={d.get('cc_name')} loss={d.get('loss_rate')}% | mbuf={m.get('free')}/{m.get('total')} leaked={m.get('leaked')}")
print(f"  nic tx={n.get('tx_pkts')} rx={n.get('rx_pkts')} loss_sim={n.get('tx_drop_sim')} | fsm zombie={f.get('zombie')} events={f.get('total_events')}")
PY
fi

echo "memaudit -f -w 15" >&3
if ! wait_log "memaudit: (PASS|FAIL)" 20; then
  echo "loi: khong doc duoc bien ban memaudit"
  exit 1
fi

echo ""
echo "kiem toan bo nho sau truyen tai:"
grep -E "mbuf pool|doi chieu|memaudit: (PASS|FAIL)" "$LOG" | tail -n 3 | sed 's/^/  /'

if ! grep -q "memaudit: PASS leaked=0 zombie=0" "$LOG"; then
  echo "ket luan: FAIL (phat hien ro ri bo nho)"
  exit 1
fi

echo ""
echo "ket luan: PASS - sha256 khop 100% duoi mat goi ${LOSS_RATE}%, bo nho mbuf bao toan 512/512."
