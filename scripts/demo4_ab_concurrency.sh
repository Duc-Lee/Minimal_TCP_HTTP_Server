#!/usr/bin/env bash
# Demo 4: Stress test da ket noi dong thoi voi ApacheBench (hoac Python ThreadPool) va kiem toan zero-leak.

set -euo pipefail

# shellcheck source=scripts/common.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/common.sh"
cd "$PROJECT_ROOT"

PORT="${PORT:-20188}"
NO_OPEN=0
pos_args=()

usage() {
  echo "Usage: $0 [--no-open] [total_requests concurrency]"
  echo "  PORT env var overrides host TCP port (default: 20188)."
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-open) NO_OPEN=1 ;;
    -h|--help) usage; exit 0 ;;
    *) pos_args+=("$1") ;;
  esac
  shift
done
: "$NO_OPEN"

require_cmds qemu-system-riscv64 python3 awk
ensure_build 0
setup_workdir xv6_demo4

fifo="$WORKDIR/qemu.in"
log_file="$WORKDIR/qemu.log"

run_benchmark() {
  local total_reqs="$1"
  local concurrency="$2"
  local url="http://127.0.0.1:${PORT}/README"
  local ab_log="$WORKDIR/ab_${concurrency}.txt"

  echo ""
  echo "--- Kich ban: ${total_reqs} requests, ${concurrency} ket noi dong thoi ---"

  if command -v ab >/dev/null 2>&1; then
    echo "lenh chay: ab -s 30 -n ${total_reqs} -c ${concurrency} ${url}"
    if ! ab -s 30 -n "$total_reqs" -c "$concurrency" "$url" >"$ab_log" 2>&1; then
      echo "loi: ab that bai" >&2
      tail -n 30 "$ab_log" >&2 || true
      exit 1
    fi
    grep -E "Concurrency Level:|Time taken for tests:|Complete requests:|Failed requests:|Requests per second:|Transfer rate:" "$ab_log" | sed 's/^/  /' || true
    echo "  phan bo do tre (ms):"
    grep -E "^ *(50|90|95|99|100)%" "$ab_log" | sed 's/^/  /' || true

    local completed failed
    completed=$(awk -F: '/Complete requests:/ { gsub(/ /, "", $2); print $2 }' "$ab_log")
    failed=$(awk -F: '/Failed requests:/ { gsub(/ /, "", $2); print $2 }' "$ab_log")
    if [[ "$completed" != "$total_reqs" || "$failed" != "0" ]]; then
      echo "loi: phat hien request that bai (complete=${completed:-0}, failed=${failed:-?})" >&2
      exit 1
    fi
  else
    echo "khong tim thay lenh ab tren may host, dung python threadpool thay the (${concurrency} workers):"
    python3 - "$PORT" "$total_reqs" "$concurrency" <<'PY'
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor

port, total, concurrency = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
request = f"GET /README HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode()

def send_request(_):
    started = time.monotonic()
    with socket.create_connection(("127.0.0.1", port), timeout=20.0) as sock:
        sock.sendall(request)
        chunks = []
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
    response = b"".join(chunks)
    ok = b"200 OK" in response and len(response) > 100
    return ok, (time.monotonic() - started) * 1000.0

started_all = time.monotonic()
with ThreadPoolExecutor(max_workers=concurrency) as pool:
    results = list(pool.map(send_request, range(total)))
elapsed = max(time.monotonic() - started_all, 1e-6)

ok_count = sum(1 for ok, _ in results if ok)
latencies_ms = sorted(ms for ok, ms in results if ok)
print(f"  Complete requests:      {ok_count}")
print(f"  Failed requests:        {total - ok_count}")
print(f"  Time taken for tests:   {elapsed:.3f} seconds")
print(f"  Requests per second:    {ok_count / elapsed:.2f} [#/sec]")
if latencies_ms:
    for pct in (50, 90, 95, 99, 100):
        idx = min(len(latencies_ms) - 1, int(round((pct / 100.0) * (len(latencies_ms) - 1))))
        print(f"    {pct:3d}%  {latencies_ms[idx]:6.0f} ms")
if ok_count != total:
    sys.exit(1)
PY
  fi
}

echo "=== DEMO 4: STRESS TEST DA KET NOI DONG THOI & KIEM TOAN BO NHO ==="

start_xv6 "$PORT" "$fifo" "$log_file"
start_httpd "$log_file"

if [[ "${#pos_args[@]}" -ge 2 ]]; then
  run_benchmark "${pos_args[0]}" "${pos_args[1]}"
else
  run_benchmark 200 8
  run_benchmark 200 50
fi

echo ""
echo "--- Kiem toan bo nho ngan xep mang sau stress test (memaudit -f -w 25) ---"
echo "memaudit -f -w 25" >&3
if ! wait_log "$log_file" "memaudit: (PASS|FAIL)" 30; then
  echo "loi: khong nhan duoc ket qua memaudit" >&2
  tail -n 30 "$log_file" >&2 || true
  exit 1
fi

grep -E "mbuf pool|e1000     :|tcp       :|doi chieu :|hoi phuc  :|memaudit: (PASS|FAIL)" "$log_file" | tail -n 6 | sed 's/^/  /' || true

if ! grep -q "memaudit: PASS leaked=0 zombie=0" "$log_file"; then
  echo "ket luan: FAIL (ro ri bo nho sau tai dong thoi)" >&2
  exit 1
fi

echo ""
echo "ket luan: PASS - phuc vu thanh cong 100% request dong thoi, leaked=0, zombie=0."
