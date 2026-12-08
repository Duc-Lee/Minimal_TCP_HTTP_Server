#!/usr/bin/env bash
# Phan tich nhanh file .pcap thu duoc tu QEMU filter-dump bang tshark hoac tcpdump.

set -euo pipefail

usage() {
  echo "Usage: $0 [pcap_file]"
  echo "  Default pcap_file: capture.pcap"
  echo "  Tao pcap bang: make qemu-pcap [PCAP_FILE=ten_file.pcap]"
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

pcap_file="${1:-capture.pcap}"

if [[ ! -f "$pcap_file" ]]; then
  echo "Khong tim thay file: $pcap_file" >&2
  echo "Chay 'make qemu-pcap' hoac 'make qemu-pcap PCAP_FILE=ten_file.pcap' truoc." >&2
  exit 1
fi

echo "================================================================"
echo " PCAP Analysis: $pcap_file"
echo "================================================================"

if command -v tshark >/dev/null 2>&1; then
  echo ""
  echo "[1] Protocol Hierarchy"
  tshark -r "$pcap_file" -q -z io,phs || true

  echo ""
  echo "[2] TCP Conversations (Throughput & Frames)"
  tshark -r "$pcap_file" -q -z conv,tcp || true

  echo ""
  echo "[3] TCP Retransmissions / Fast Retransmit / Dup-ACKs / ZeroWindow"
  read -r retx fast_retx dup_ack out_of_order zero_window tcp_rst < <(
    { tshark -r "$pcap_file" -Y "tcp" -T fields -E separator=$'\t' \
        -e tcp.analysis.retransmission \
        -e tcp.analysis.fast_retransmission \
        -e tcp.analysis.duplicate_ack \
        -e tcp.analysis.out_of_order \
        -e tcp.analysis.zero_window \
        -e tcp.flags.reset 2>/dev/null || true; } |
    awk -F'\t' '
      BEGIN { retx=0; fast=0; dup=0; ooo=0; zwin=0; rst=0 }
      {
        if ($1 != "") retx++
        if ($2 != "") fast++
        if ($3 != "") dup++
        if ($4 != "") ooo++
        if ($5 != "") zwin++
        if ($6 == "1" || $6 == "True") rst++
      }
      END { printf "%d %d %d %d %d %d\n", retx, fast, dup, ooo, zwin, rst }
    '
  )
  printf "  Retransmission (incl. Fast Retx) : %s\n" "$retx"
  printf "  Fast Retransmit                  : %s\n" "$fast_retx"
  printf "  Duplicate ACK                    : %s\n" "$dup_ack"
  printf "  Out-of-Order                     : %s\n" "$out_of_order"
  printf "  Zero Window                      : %s\n" "$zero_window"
  printf "  TCP RST                          : %s\n" "$tcp_rst"

  echo ""
  echo "[4] HTTP Summary"
  tshark -r "$pcap_file" -q -z http,stat || true
elif command -v tcpdump >/dev/null 2>&1; then
  echo "(Chua cai tshark -> dung tcpdump fallback; cai them: sudo apt install tshark wireshark)"
  echo ""
  echo "[1] Tong so goi tin"
  { tcpdump -nn -r "$pcap_file" 2>/dev/null || true; } | wc -l
  echo ""
  echo "[2] 30 goi tin TCP/ARP dau tien"
  tcpdump -nn -r "$pcap_file" -c 30 2>/dev/null || true
else
  echo "Can cai dat tshark hoac tcpdump: sudo apt install tshark wireshark" >&2
  exit 1
fi

echo ""
echo "Mo do hoa TCP Stream Graphs trong Wireshark:"
echo "  wireshark \"$pcap_file\""
echo "  -> Chon 1 goi TCP -> Statistics -> TCP Stream Graphs ->"
echo "     Time Sequence (Stevens) / Throughput / Round Trip Time / Window Scaling"
