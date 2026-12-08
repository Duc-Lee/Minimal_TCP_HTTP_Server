#!/usr/bin/env bash
# Shared shell helpers for xv6-riscv demo scripts (sourced, not executed directly).

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ARTIFACTS_DIR="${OUT_DIR:-$PROJECT_ROOT/artifacts}"

WORKDIR=""
QEMU_PID=""

stop_qemu() {
  exec 3>&- 2>/dev/null || true
  if [[ -n "${QEMU_PID:-}" ]] && kill -0 "$QEMU_PID" 2>/dev/null; then
    kill "$QEMU_PID" 2>/dev/null || true
    wait "$QEMU_PID" 2>/dev/null || true
  fi
  QEMU_PID=""
}

cleanup() {
  stop_qemu
  if [[ -n "${WORKDIR:-}" ]] && [[ -d "$WORKDIR" ]]; then
    rm -rf "$WORKDIR"
  fi
}

setup_workdir() {
  local prefix="${1:-xv6_demo}"
  local tmp_base="${TMPDIR:-/tmp}"
  WORKDIR="$(mktemp -d "${tmp_base%/}/${prefix}.XXXXXX")"
  trap cleanup EXIT INT TERM
}

require_cmds() {
  local missing=()
  local cmd
  for cmd in "$@"; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
      missing+=("$cmd")
    fi
  done
  if [[ "${#missing[@]}" -gt 0 ]]; then
    echo "loi: thieu cong cu bat buoc tren may host: ${missing[*]}" >&2
    exit 1
  fi
}

ensure_build() {
  local need_largefile="${1:-0}"
  if [[ ! -f "$PROJECT_ROOT/kernel/kernel" ]] || [[ ! -f "$PROJECT_ROOT/fs.img" ]] || \
     [[ "$need_largefile" -eq 1 && ! -f "$PROJECT_ROOT/user/largefile.bin" ]]; then
    echo "dang bien dich kernel va fs.img..." >&2
    make -C "$PROJECT_ROOT" -j4 kernel/kernel fs.img >/dev/null
  fi
}

wait_log() {
  local log_file="$1"
  local pattern="$2"
  local timeout_sec="$3"
  local ticks=0
  local max_ticks=$((timeout_sec * 5))
  while [[ "$ticks" -lt "$max_ticks" ]]; do
    if grep -Eq "$pattern" "$log_file" 2>/dev/null; then
      return 0
    fi
    sleep 0.2
    ticks=$((ticks + 1))
  done
  return 1
}

start_xv6() {
  local port="$1"
  local fifo="$2"
  local log_file="$3"
  local rst_port=$((port + 1))

  rm -f "$fifo"
  mkfifo "$fifo"
  exec 3<>"$fifo"

  qemu-system-riscv64 \
    -machine virt -bios none -kernel "$PROJECT_ROOT/kernel/kernel" -m 128M -smp 3 -nographic \
    -global virtio-mmio.force-legacy=false \
    -drive "file=$PROJECT_ROOT/fs.img,if=none,format=raw,id=x0" \
    -device virtio-blk-device,drive=x0,bus=virtio-mmio-bus.0 \
    -netdev "user,id=net0,hostfwd=tcp::${port}-:80,hostfwd=tcp::${rst_port}-:81" \
    -device e1000,netdev=net0,bus=pcie.0 \
    <"$fifo" >"$log_file" 2>&1 &
  QEMU_PID=$!

  if ! wait_log "$log_file" "init: starting sh" 15; then
    echo "loi: khong khoi dong duoc xv6 tren cong $port" >&2
    tail -n 40 "$log_file" >&2 || true
    exit 1
  fi
}

start_httpd() {
  local log_file="$1"
  shift || true
  local flags="$*"

  if [[ -n "$flags" ]]; then
    echo "httpd ${flags} &" >&3
  else
    echo "httpd &" >&3
  fi

  if ! wait_log "$log_file" "httpd: port 80" 8; then
    echo "loi: httpd khong khoi dong duoc" >&2
    tail -n 40 "$log_file" >&2 || true
    exit 1
  fi
  sleep 0.4
}

fetch_url() {
  curl --noproxy '*' -s -S "$@"
}

can_open_gui() {
  local no_open="${1:-0}"
  [[ "$no_open" -eq 0 ]] && [[ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]]
}
