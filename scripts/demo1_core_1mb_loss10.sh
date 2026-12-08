#!/usr/bin/env bash
# Demo 1: Tai file 1 MB that tren dia duoi dieu kien mat goi (mac dinh 10%) va doi chieu SHA-256.

set -euo pipefail

# shellcheck source=scripts/common.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/common.sh"
cd "$PROJECT_ROOT"

PORT="${PORT:-20180}"
LOSS_RATE="10"
NO_OPEN=0

usage() {
  echo "Usage: $0 [--no-open] [loss_rate_pct]"
  echo "  PORT env var overrides host TCP port (default: 20180)."
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-open) NO_OPEN=1 ;;
    -h|--help) usage; exit 0 ;;
    *) LOSS_RATE="$1" ;;
  esac
  shift
done
: "$NO_OPEN"

require_cmds qemu-system-riscv64 curl sha256sum awk
ensure_build 1
setup_workdir xv6_demo1

fifo="$WORKDIR/qemu.in"
log_file="$WORKDIR/qemu.log"
download_path="$WORKDIR/largefile.bin"

echo "=== DEMO 1: TAI FILE 1 MB DUOI MAT GOI ${LOSS_RATE}% & KIEM CHUNG SHA-256 ==="

start_xv6 "$PORT" "$fifo" "$log_file"

echo "setloss ${LOSS_RATE}" >&3
wait_log "$log_file" "set loss rate" 5 || true
start_httpd "$log_file"

echo "-> cau hinh e1000 packet loss = ${LOSS_RATE}%, bat dau tai largefile.bin (1,048,576 bytes)..."
stats=$(fetch_url -o "$download_path" -m 90 \
  -w "%{http_code} %{size_download} %{time_total} %{speed_download}" \
  "http://127.0.0.1:${PORT}/largefile.bin")

http_code=$(awk '{print $1}' <<<"$stats")
bytes_received=$(awk '{print $2}' <<<"$stats")
elapsed_sec=$(awk '{printf "%.2f", $3}' <<<"$stats")
speed_kbps=$(awk '{printf "%.1f", $4 / 1024}' <<<"$stats")

expected_sha=$(sha256sum "$PROJECT_ROOT/user/largefile.bin" | awk '{print $1}')
actual_sha=$(sha256sum "$download_path" | awk '{print $1}')

echo ""
echo "ket qua truyen tai:"
echo "  ma phan hoi http : $http_code"
echo "  dung luong nhan  : $bytes_received / 1048576 bytes"
echo "  thoi gian tai    : ${elapsed_sec} s (${speed_kbps} KB/s)"
echo "  sha256 file goc  : $expected_sha"
echo "  sha256 file tai  : $actual_sha"

if [[ "$http_code" != "200" || "$bytes_received" != "1048576" || "$expected_sha" != "$actual_sha" ]]; then
  echo "ket luan: FAIL (du lieu khong toan ven)" >&2
  exit 1
fi

echo "setloss 0" >&3
echo "memaudit -f -w 15" >&3
if ! wait_log "$log_file" "memaudit: (PASS|FAIL)" 20; then
  echo "loi: khong doc duoc bien ban memaudit" >&2
  tail -n 30 "$log_file" >&2 || true
  exit 1
fi

echo ""
echo "kiem toan bo nho sau truyen tai:"
grep -E "mbuf pool|doi chieu|memaudit: (PASS|FAIL)" "$log_file" | tail -n 3 | sed 's/^/  /' || true

if ! grep -q "memaudit: PASS leaked=0 zombie=0" "$log_file"; then
  echo "ket luan: FAIL (phat hien ro ri bo nho)" >&2
  exit 1
fi

echo ""
echo "ket luan: PASS - sha256 khop 100% duoi mat goi ${LOSS_RATE}%, bo nho mbuf bao toan 512/512."
