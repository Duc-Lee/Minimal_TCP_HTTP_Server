# Minimal TCP/IP Stack & HTTP/1.1 Server in xv6-riscv

An in-kernel TCP/IP network stack, BSD socket layer, zero-copy HTTP/1.1 web server, and real-time telemetry suite built on xv6 (64-bit RISC-V).

## Features

- **E1000 NIC Driver (`kernel/e1000.c`)**: Intel 82540EM PCI driver with 32 TX / 32 RX DMA descriptors, hardware interrupt handling (`RXT0`), eager TX descriptor reclaim, and a runtime packet-loss simulator (`0%–100%`) controlled via `setloss`.
- **Zero-Leak Memory Pool (`kernel/mbuf.c`)**: Fixed 512-buffer `mbuf` pool with reference counting, blocking allocation (`mbufalloc_wait`), and full-stack memory auditing (`sys_memaudit`, including O(1) `NETAUDIT_FAST` polling mode).
- **Ethernet, ARP & IPv4 (`kernel/eth.c`, `arp.c`, `ip.c`, `checksum.c`)**: Ethernet II framing, ARP cache with expiry and bounded pending queue, IPv4 header handling, and RFC 1071 checksum.
- **TCP Stack (`kernel/tcp*.c`)**:
  - 11-state RFC 793 FSM, 32-slot PCB pool with FIFO accept backlog, `TIME_WAIT` 2MSL cleanup, half-close, `RST` abort handling, and Out-of-Order (OOO) reassembly queue.
  - Window Scale (RFC 7323), Jacobson/Karels RTO (RFC 6298), Fast Retransmit & Fast Recovery (RFC 5681).
  - Switchable congestion control (`setcc`): TCP Reno, 4-phase Google BBR (`STARTUP`, `DRAIN`, `PROBE_BW`, `PROBE_RTT`), and Basic fixed-window baseline.
  - Microsecond hardware timing via RISC-V `rdtime` / `rdcycle` (`kernel/hwclock.c`) and a 256-entry kernel `cwnd`/FSM event ring buffer (`sys_tcpevents`).
- **Storage, Socket VFS & Zero-Copy (`kernel/sock.c`, `sysnet.c`, `fs.c`)**: Doubly-indirect block support for 1 MB+ files (`largefile.bin`), BSD socket syscalls mapped onto xv6 `FD_SOCK` descriptors, and `sys_sendfile()` transferring directly from disk buffer cache into `mbuf` chains without user-space copies.
- **HTTP/1.1 Server & Telemetry (`user/httpd.c`, `user/index.html`, `user/tcptrace.c`)**:
  - Pre-fork 8-worker HTTP/1.1 server supporting persistent Keep-Alive connections, static files, `sys_sendfile()` (or `?rw=1` / `-r` fallback), and JSON telemetry endpoints (`/api/metrics`, `/api/events`).
  - Self-contained offline Live Monitoring Dashboard (`user/index.html`) plotting live `cwnd`/BBR phases, 512-`mbuf` audit bars, NIC/RTT metrics, FSM counts, and `sendfile` vs `read/write` CPU cycles.
  - In-guest CLI diagnostics: `netstat`, `memaudit`, `tcptrace` (ANSI + `cwnd` sparkline), `hwclock`, `setcc`, and `setloss`.

## Layout

- `kernel/` — E1000 driver, `mbuf` pool, Ethernet/ARP/IPv4/TCP stack, socket VFS, `sendfile`, and `hwclock`.
- `user/` — `httpd`, offline dashboard (`index.html`), and CLI tools (`netstat`, `memaudit`, `tcptrace`, `hwclock`, `setcc`, `setloss`).
- `tests/` — Automated QEMU-based TCP/HTTP regression suites (`run_tests.py`).
- `scripts/` — Demo benchmarks and `cwnd` plotting utility (`plot_cwnd.py`).

## Requirements

On Ubuntu / Debian:

```bash
sudo apt update
sudo apt install -y gcc-riscv64-linux-gnu qemu-system-riscv python3
```

Optional tools for concurrency benchmarks and chart rendering:

```bash
sudo apt install -y apache2-utils python3-pil
```

## Build and Run

1. Build the kernel and filesystem image:
   ```bash
   make -j$(nproc)
   make fs.img
   ```

2. Boot xv6 in QEMU (forwards host `127.0.0.1:20080` to guest port `80`):
   ```bash
   make qemu
   ```
   *(Exit QEMU: press `Ctrl-A` then `x`.)*

3. Start the HTTP server inside the xv6 shell:
   ```sh
   $ httpd &
   httpd: port 80
   ```

4. Access from the host machine:
   - Live Dashboard: open `http://127.0.0.1:20080/` in a browser.
   - Telemetry JSON: `curl http://127.0.0.1:20080/api/metrics`
   - 1 MB file download: `curl -o dl.bin http://127.0.0.1:20080/largefile.bin`

## xv6 Shell Utilities

| Command | Description |
|---|---|
| `httpd [-r] [-b] [port]` | Start 8-worker HTTP/1.1 server (`-r`: force `read/write`, `-b`: print `rdcycle` benchmark logs). |
| `setcc [0\|1\|2\|reno\|bbr\|basic\|status]` | Switch congestion control algorithm at runtime (`0`: Reno, `1`: BBR, `2`: Basic). |
| `setloss <0..100>` | Configure simulated TX packet drop percentage in the E1000 driver. |
| `netstat [-a\|-d\|-e [N] [-j]\|-E\|-t]` | Inspect TCP connections, dump kernel event ring buffer, or run kernel selftests. |
| `memaudit [-f] [-w] [-j] [-q <sec>]` | Verify 512/512 `mbuf` accounting (`leaked=0`, `zombie=0`) or stream L2/L3 telemetry. |
| `tcptrace [-p] [frames]` | Real-time console monitor showing FSM states, BBR phase, bars, and `cwnd` sparkline. |
| `hwclock [rtt [n]]` | Inspect RISC-V timebase calibration and live per-connection RTT / delivery rate. |

## Testing and Demos

Run the full automated network and HTTP regression suite:

```bash
python3 tests/run_tests.py
```

Run a subset by keyword (e.g., `bbr`, `sendfile`, `telemetry`):

```bash
python3 tests/run_tests.py web_telemetry
```

Run the end-to-end demo scripts (pass `--no-open` in headless environments):

```bash
./scripts/demo1_core_1mb_loss10.sh --no-open
./scripts/demo2_reno_vs_bbr.sh --no-open
./scripts/demo3_sendfile_benchmark.sh --no-open
./scripts/demo4_ab_concurrency.sh --no-open
```

Run original xv6 kernel regression tests:

```bash
python3 ./test-xv6.py usertests
```

## References

- RFC 791: Internet Protocol (IPv4)
- RFC 793: Transmission Control Protocol (TCP)
- RFC 826: Ethernet Address Resolution Protocol (ARP)
- RFC 1071: Computing the Internet Checksum
- RFC 5681: TCP Congestion Control
- RFC 6298: Computing TCP's Retransmission Timer
- RFC 7323: TCP Extensions for High Performance (Window Scale)
- BBR Congestion Control (Cardwell et al., ACM Queue 2016)
- Intel 8254x 1000BASE-T Software Developer's Manual (E1000)
- MIT 6.S081 / xv6-riscv (https://github.com/mit-pdos/xv6-riscv)
