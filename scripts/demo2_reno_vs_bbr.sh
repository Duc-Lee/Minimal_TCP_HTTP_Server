#!/usr/bin/env bash
# Demo 2: So sanh hieu nang TCP Reno va Google BBR khi tai file 1 MB duoi mat goi.

set -euo pipefail

# shellcheck source=scripts/common.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/common.sh"
cd "$PROJECT_ROOT"

PORT="${PORT:-20182}"
LOSS_RATE="10"
NO_OPEN=0
CHART_PNG="${CHART_PNG:-$ARTIFACTS_DIR/demo2_reno_vs_bbr.png}"

usage() {
  echo "Usage: $0 [--no-open] [-o|--output CHART_PNG] [loss_rate_pct]"
  echo "  PORT env var overrides host TCP port (default: 20182)."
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
    *) LOSS_RATE="$1" ;;
  esac
  shift
done

require_cmds qemu-system-riscv64 curl sha256sum awk python3
ensure_build 1
setup_workdir xv6_demo2

fifo="$WORKDIR/qemu.in"
log_file="$WORKDIR/qemu.log"

echo "=== DEMO 2: SO SANH TCP RENO VS GOOGLE BBR (MAT GOI ${LOSS_RATE}%, FILE 1 MB) ==="

start_xv6 "$PORT" "$fifo" "$log_file"
start_httpd "$log_file"

echo "setloss ${LOSS_RATE}" >&3
wait_log "$log_file" "set loss rate" 5 || true
sleep 0.3

expected_sha=$(sha256sum "$PROJECT_ROOT/user/largefile.bin" | awk '{print $1}')

download_with_cc() {
  local cc_id="$1"
  local dest_path="$2"
  echo "setcc ${cc_id}" >&3
  sleep 0.4
  fetch_url -o "$dest_path" -m 90 \
    -w "%{http_code} %{size_download} %{time_total} %{speed_download}" \
    "http://127.0.0.1:${PORT}/largefile.bin"
}

capture_tcptrace() {
  local marker="$1"
  local dest_json="$2"
  echo "echo BEGIN_${marker}" >&3
  echo "tcptrace --json" >&3
  echo "echo END_${marker}" >&3
  wait_log "$log_file" "(^|\\$ )END_${marker}$" 12 || true

  python3 - "$log_file" "$marker" "$dest_json" <<'PY'
import json
import re
import sys

log_path, marker, dest_path = sys.argv[1], sys.argv[2], sys.argv[3]
with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
    lines = f.read().splitlines()

in_block = False
begin_re = re.compile(rf"^(?:\$\s*)?BEGIN_{re.escape(marker)}$")
end_re = re.compile(rf"^(?:\$\s*)?END_{re.escape(marker)}$")
json_re = re.compile(r'(\{"cc_name":[^\r\n]+\]\})')

for line in lines:
    text = line.strip()
    if begin_re.match(text):
        in_block = True
        continue
    if end_re.match(text):
        in_block = False
        continue
    if in_block:
        match = json_re.search(text)
        if not match:
            continue
        try:
            payload = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        with open(dest_path, "w", encoding="utf-8") as out_file:
            json.dump(payload, out_file)
        break
PY
}

echo "-> [1/2] dang tai 1 MB voi TCP Reno (setcc 0, loss ${LOSS_RATE}%)..."
reno_stats=$(download_with_cc 0 "$WORKDIR/reno.bin")
reno_code=$(awk '{print $1}' <<<"$reno_stats")
reno_size=$(awk '{print $2}' <<<"$reno_stats")
reno_sec=$(awk '{printf "%.2f", $3}' <<<"$reno_stats")
reno_kbps=$(awk '{printf "%.1f", $4 / 1024}' <<<"$reno_stats")
reno_sha=$(sha256sum "$WORKDIR/reno.bin" | awk '{print $1}')
capture_tcptrace "RENO" "$WORKDIR/reno_raw.json"

sleep 0.6

echo "-> [2/2] dang tai 1 MB voi Google BBR (setcc 1, loss ${LOSS_RATE}%)..."
bbr_stats=$(download_with_cc 1 "$WORKDIR/bbr.bin")
bbr_code=$(awk '{print $1}' <<<"$bbr_stats")
bbr_size=$(awk '{print $2}' <<<"$bbr_stats")
bbr_sec=$(awk '{printf "%.2f", $3}' <<<"$bbr_stats")
bbr_kbps=$(awk '{printf "%.1f", $4 / 1024}' <<<"$bbr_stats")
bbr_sha=$(sha256sum "$WORKDIR/bbr.bin" | awk '{print $1}')
capture_tcptrace "BBR" "$WORKDIR/bbr_raw.json"

if [[ "$reno_code" != "200" || "$reno_size" != "1048576" || "$reno_sha" != "$expected_sha" ]]; then
  echo "loi: luot tai TCP Reno khong hop le (code=$reno_code size=$reno_size)" >&2
  exit 1
fi
if [[ "$bbr_code" != "200" || "$bbr_size" != "1048576" || "$bbr_sha" != "$expected_sha" ]]; then
  echo "loi: luot tai Google BBR khong hop le (code=$bbr_code size=$bbr_size)" >&2
  exit 1
fi

speedup=$(awk -v r="$reno_sec" -v b="$bbr_sec" 'BEGIN { if (b > 0) printf "%.2f", r / b; else print "0.00" }')

echo ""
echo "bang so sanh ket qua thuc nghiem (1,048,576 bytes, loss ${LOSS_RATE}%):"
echo "--------------------------------------------------------------------"
printf "%-22s | %-12s | %-14s | %-10s\n" "Thuat toan" "Thoi gian" "Thong luong" "SHA-256"
echo "--------------------------------------------------------------------"
printf "%-22s | %-12s | %-14s | %-10s\n" "TCP Reno (RFC 5681)" "${reno_sec} s" "${reno_kbps} KB/s" "KHOP 100%"
printf "%-22s | %-12s | %-14s | %-10s\n" "Google BBR (4-Phase)" "${bbr_sec} s" "${bbr_kbps} KB/s" "KHOP 100%"
echo "--------------------------------------------------------------------"
echo "he so tang toc (BBR so voi Reno): ${speedup}x"

reno_events="$WORKDIR/reno_events.json"
bbr_events="$WORKDIR/bbr_events.json"

if python3 - "$WORKDIR/reno_raw.json" "$WORKDIR/bbr_raw.json" "$reno_events" "$bbr_events" <<'PY'
import json
import sys

for src, dst, target_cc in (
    (sys.argv[1], sys.argv[3], "RENO"),
    (sys.argv[2], sys.argv[4], "BBR"),
):
    try:
        with open(src, "r", encoding="utf-8") as f:
            payload = json.load(f)
    except Exception:
        sys.exit(1)
    filtered = [ev for ev in payload.get("events", []) if ev.get("cc") == target_cc]
    if not filtered:
        sys.exit(1)
    payload["events"] = filtered
    with open(dst, "w", encoding="utf-8") as f:
        json.dump(payload, f)
PY
then
  plot_args=(
    --compare "TCP Reno (Loss ${LOSS_RATE}%):${reno_events}" "Google BBR (Loss ${LOSS_RATE}%):${bbr_events}"
    -o "$CHART_PNG"
    --title "So sanh cwnd: TCP Reno vs Google BBR (Loss ${LOSS_RATE}%)"
  )
  if ! can_open_gui "$NO_OPEN"; then
    plot_args+=(--no-open)
  fi
  python3 "$PROJECT_ROOT/scripts/plot_cwnd.py" "${plot_args[@]}"
  echo "bieu do so sanh: $CHART_PNG"
else
  echo "canh bao: khong tach duoc su kien tcptrace --json de ve bieu do PNG" >&2
fi

echo "ket luan: PASS"
