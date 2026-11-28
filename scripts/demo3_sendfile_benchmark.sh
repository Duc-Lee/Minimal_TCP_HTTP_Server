#!/usr/bin/env bash
# demo 3: do chu ky cpu (rdcycle) giua read/write truyen thong va zero-copy sys_sendfile

set -e

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

BASE_PORT="${PORT:-20184}"
ROUNDS="${1:-3}"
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
echo "ket luan: PASS"
