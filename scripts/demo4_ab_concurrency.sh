#!/usr/bin/env bash
# demo 4: stress test da ket noi dong thoi voi apachebench va kiem toan zero-leak

set -e

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

PORT="${PORT:-20188}"
RST_PORT=$((PORT + 1))
NO_OPEN=0
POS_ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --no-open) NO_OPEN=1 ;;
    *) POS_ARGS+=("$1") ;;
  esac
  shift
done
TMP_DIR="$(mktemp -d /tmp/xv6_demo4.XXXXXX)"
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

run_bench_case() {
  local total_req="$1"
  local conc="$2"
  local url="http://127.0.0.1:${PORT}/index.html"
  local ab_out="$TMP_DIR/ab_${conc}.txt"

  echo ""
  echo "--- Kich ban: ${total_req} requests, ${conc} ket noi dong thoi ---"

  if command -v ab >/dev/null 2>&1; then
    echo "lenh chay: ab -n ${total_req} -c ${conc} ${url}"
    ab -s 30 -n "$total_req" -c "$conc" "$url" >"$ab_out" 2>&1
    grep -E "Concurrency Level:|Time taken for tests:|Complete requests:|Failed requests:|Requests per second:|Transfer rate:" "$ab_out" | sed 's/^/  /'
    echo "  phan bo do tre (ms):"
    grep -E "^ *(50|90|95|99|100)%" "$ab_out" | sed 's/^/  /'

    local failed complete
    complete=$(awk -F: '/Complete requests:/ { gsub(/ /, "", $2); print $2 }' "$ab_out")
    failed=$(awk -F: '/Failed requests:/ { gsub(/ /, "", $2); print $2 }' "$ab_out")
    if [ "$complete" != "$total_req" ] || [ "$failed" != "0" ]; then
      echo "loi: phat hien request that bai (complete=$complete, failed=$failed)"
      exit 1
    fi
  else
    echo "khong tim thay lenh ab tren may host, dung python threadpool thay the (${conc} workers):"
    python3 - "$PORT" "$total_req" "$conc" <<'PY'
import socket, sys, time
from concurrent.futures import ThreadPoolExecutor

port, total, conc = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
req = f"GET /index.html HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode()

def one(_):
    t0 = time.time()
    s = socket.create_connection(("127.0.0.1", port), timeout=20.0)
    s.sendall(req)
    chunks = []
    while True:
        d = s.recv(4096)
        if not d:
            break
        chunks.append(d)
    s.close()
    raw = b"".join(chunks)
    ok = b"200 OK" in raw and len(raw) > 100
    return ok, (time.time() - t0) * 1000.0

t_start = time.time()
with ThreadPoolExecutor(max_workers=conc) as pool:
    res = list(pool.map(one, range(total)))
elapsed = time.time() - t_start

oks = sum(1 for ok, _ in res if ok)
lats = sorted(dt for ok, dt in res if ok)
print(f"  Complete requests:      {oks}")
print(f"  Failed requests:        {total - oks}")
print(f"  Time taken for tests:   {elapsed:.3f} seconds")
print(f"  Requests per second:    {oks / elapsed:.2f} [#/sec]")
if lats:
    for p in (50, 90, 95, 99, 100):
        idx = min(len(lats) - 1, int(round((p / 100.0) * (len(lats) - 1))))
        print(f"    {p:3d}%  {lats[idx]:6.0f} ms")
if oks != total:
    sys.exit(1)
PY
  fi
}

echo "=== DEMO 4: STRESS TEST DA KET NOI DONG THOI & KIEM TOAN BO NHO ==="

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
sleep 0.5
echo "-> Live Web Dashboard: http://127.0.0.1:${PORT}/ (API: /api/metrics)"

if [ "${#POS_ARGS[@]}" -ge 2 ]; then
  run_bench_case "${POS_ARGS[0]}" "${POS_ARGS[1]}"
else
  run_bench_case 200 8
  run_bench_case 200 50
fi

curl -s -S -m 10 "http://127.0.0.1:${PORT}/api/metrics" -o "$TMP_DIR/metrics.json" || true
if [ -s "$TMP_DIR/metrics.json" ]; then
  echo ""
  echo "--- Telemetry live (/api/metrics) truoc memaudit ---"
  python3 - "$TMP_DIR/metrics.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
m, f, n = d.get("mem", {}), d.get("fsm", {}), d.get("nic", {})
print(f"  mbuf={m.get('free')}/{m.get('total')} leaked={m.get('leaked')} | fsm active={f.get('active')} tw={f.get('time_wait')} zombie={f.get('zombie')} | nic tx={n.get('tx_pkts')}")
PY
fi

echo ""
echo "--- Kiem toan bo nho ngan xep mang sau stress test (memaudit -f -w 25) ---"
echo "memaudit -f -w 25" >&3
if ! wait_log "memaudit: (PASS|FAIL)" 30; then
  echo "loi: khong nhan duoc ket qua memaudit"
  exit 1
fi

grep -E "mbuf pool|e1000     :|tcp       :|doi chieu :|hoi phuc  :|memaudit: (PASS|FAIL)" "$LOG" | tail -n 6 | sed 's/^/  /'

if ! grep -q "memaudit: PASS leaked=0 zombie=0" "$LOG"; then
  echo "ket luan: FAIL (ro ri bo nho sau tai dong thoi)"
  exit 1
fi

echo ""
echo "ket luan: PASS - phuc vu thanh cong 100% request dong thoi, leaked=0, zombie=0."
