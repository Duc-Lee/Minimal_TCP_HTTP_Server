# Minimal TCP/IP Stack & HTTP/1.1 Server in xv6-riscv

An in-kernel TCP/IP stack, BSD socket layer, zero-copy `sys_sendfile()` HTTP/1.1 server, and diagnostic toolkit built on [xv6-riscv](https://github.com/mit-pdos/xv6-riscv) (64-bit RISC-V).

## Features

- **E1000 NIC driver** (`kernel/e1000.c`, `kernel/pci.c`): Intel 82540EM PCI driver with 32 TX / 32 RX DMA rings, `RXT0` interrupt handling, eager TX descriptor reclaim, and a runtime TX packet-loss simulator (`0–100%`) via `setloss`.
- **Zero-leak `mbuf` pool** (`kernel/mbuf.c`): fixed 512-buffer refcounted pool with blocking allocation (`mbufalloc_wait`) and full-stack conservation accounting audited via `sys_memaudit` (including O(1) `NETAUDIT_FAST` polling).
- **Ethernet, ARP & IPv4** (`kernel/eth.c`, `arp.c`, `ip.c`, `checksum.c`): Ethernet II framing, ARP cache with expiry and bounded pending queue, IPv4 packet handling, and RFC 1071 checksums.
- **TCP & congestion control** (`kernel/tcp*.c`, `hwclock.c`, `ringbuf.c`):
  - 11-state RFC 793 FSM, 32-PCB pool with FIFO accept backlog, `TIME_WAIT` 2MSL expiry and emergency reuse, half-close, `RST` abort cleanup, and out-of-order reassembly queue.
  - Window Scale (RFC 7323), Jacobson/Karels RTO with exponential backoff (RFC 6298), Fast Retransmit & Fast Recovery (RFC 5681), `TCP_MSS = 1400`.
  - Runtime-switchable congestion control (`setcc`): TCP Reno, 4-phase Google BBR (`STARTUP`, `DRAIN`, `PROBE_BW`, `PROBE_RTT`), and a fixed-window Basic baseline.
  - Microsecond RISC-V `rdtime` / per-process `rdcycle` timing and a 256-entry kernel `cwnd`/FSM event ring (`sys_tcpevents`).
- **Storage, sockets & zero-copy** (`kernel/fs.c`, `sock.c`, `sendfile.c`, `sysnet.c`): doubly-indirect inode blocks for 1 MB+ files (`user/largefile.bin`), `FD_SOCK` VFS integration, and `sys_sendfile()` copying directly from the buffer cache (`bio`) into `mbuf` chains.
- **HTTP/1.1 server** (`user/httpd.c`): 8-worker pre-fork server (`BACKLOG = 64`) supporting HTTP/1.0 & HTTP/1.1 Keep-Alive, `GET`/`HEAD`, MIME types (`GET /` serves `README`, `/favicon.ico` returns `204`), `sys_sendfile()` by default with `?rw=1` / `-r` fallback, and `-b` `rdcycle` logging.

## Requirements

Ubuntu / Debian:

```bash
sudo apt update
sudo apt install -y build-essential gcc-riscv64-linux-gnu qemu-system-riscv python3 curl
```

Optional tools for load testing, chart generation, and packet analysis:

```bash
sudo apt install -y apache2-utils python3-pil tshark wireshark
```

## Build & Run

Build the kernel and filesystem image (creates `user/largefile.bin` automatically):

```bash
make -j"$(nproc)" kernel/kernel fs.img
```

Boot xv6 in QEMU (forwards host `127.0.0.1:20080` to guest port `80` and `20081` to closed port `81`):

```bash
make qemu
```

Inside the xv6 shell, start the HTTP server:

```sh
$ httpd &
httpd: port 80
```

Query from the host (exit QEMU with `Ctrl-A` then `x`):

```bash
curl --noproxy '*' -i http://127.0.0.1:20080/
curl --noproxy '*' -o artifacts/largefile.bin --create-dirs http://127.0.0.1:20080/largefile.bin
sha256sum user/largefile.bin artifacts/largefile.bin
```

## Shell Utilities

| Command | Description |
|---|---|
| `httpd [-r] [-b] [port]` | Start 8-worker HTTP/1.1 server (`-r`: force `read/write`, `-b`: print `rdcycle` stats). |
| `setcc [0\|1\|2\|reno\|bbr\|basic\|status]` | Switch congestion control at runtime (`0`: Reno, `1`: BBR, `2`: Basic). |
| `setloss <0..100>` | Set simulated E1000 TX drop percentage (`0` disables loss). |
| `netstat [-a\|-d\|-e [N] [-j]\|-E\|-t]` | List TCP PCBs, dump event ring (`-e -j`), or run kernel selftests (`-t`, `-E`). |
| `memaudit [-f] [-w [sec]] [-j] [-k] [-q <sec>]` | Audit 512/512 `mbuf` conservation (`leaked=0`, `zombie=0`) or stream telemetry (`-w`). |
| `tcptrace [-p] [--json\|-j] [-n N] [frames]` | Live ANSI TCP monitor with `cwnd` sparkline, or JSON event dump (`--json`). |
| `hwclock [rtt [n]]` | Check RISC-V timebase monotonicity and live per-connection RTT / delivery rate. |

## System Calls

Added syscalls (`kernel/syscall.h`):

| # | Name | Description |
|---|---|---|
| 23–27 | `socket`, `bind`, `listen`, `accept`, `connect` | BSD TCP socket API over `FD_SOCK` |
| 28–29 | `set_loss_rate`, `get_loss_rate` | E1000 TX packet-loss simulator control |
| 30 | `netstat` | Active TCP PCB snapshot and kernel selftests |
| 31–32 | `set_cc`, `get_cc` | Congestion control algorithm selection |
| 33 | `sendfile` | Zero-copy file-to-socket transfer |
| 34 | `memaudit` | Full-stack `mbuf` & PCB leak audit and L2/L3 counters |
| 35 | `cpucycles` | Per-process RISC-V `rdcycle` accounting |
| 36 | `tcpevents` | 256-entry `cwnd`/BBR event ring and 11-state FSM counts |

## Packet Capture

Capture all guest traffic via QEMU `filter-dump` (zero overhead inside xv6) and summarize with `tshark` / `tcpdump`:

```bash
make qemu-pcap PCAP_FILE=capture.pcap
make pcap-summary PCAP_FILE=capture.pcap
```

Python test suites also honor `XV6_PCAP=<file.pcap>`.

## Testing

Run the automated TCP, HTTP/1.1, and telemetry regression suite:

```bash
python3 tests/run_tests.py                 # Standard suites (10 suites)
python3 tests/run_tests.py --list          # List all 12 suites
python3 tests/run_tests.py tcp             # Filter by category (tcp | http | telemetry)
python3 tests/run_tests.py bbr sendfile    # Filter by keyword
python3 tests/run_tests.py --all           # Include heavy loss stress & CC matrix
```

Telemetry suites (`test_event_ring`, `test_mbuf_audit`, `test_cc_loss_matrix`) accept `--save` (writes outputs to `artifacts/<suite>/`), `--output-dir <dir>`, and `--no-open`.

Run upstream xv6 kernel tests:

```bash
python3 ./test-xv6.py usertests
```

## Demos & Plotting

End-to-end demo scripts (charts default to `artifacts/`, override with `OUT_DIR` or `-o`; pass `--no-open` when headless):

```bash
./scripts/demo1_core_1mb_loss10.sh --no-open
./scripts/demo2_reno_vs_bbr.sh --no-open
./scripts/demo3_sendfile_benchmark.sh --no-open
./scripts/demo4_ab_concurrency.sh --no-open
```

Plot `cwnd` traces or comparison reports directly:

```bash
python3 scripts/plot_cwnd.py -i trace.log -o artifacts/cwnd.png --no-open
python3 scripts/plot_cwnd.py --compare Reno:reno.json BBR:bbr.json -o artifacts/compare.png --html artifacts/report.html --no-open
```

## References

- RFC 791 (IPv4), RFC 793 (TCP), RFC 826 (ARP), RFC 1071 (Internet Checksum)
- RFC 5681 (TCP Congestion Control), RFC 6298 (RTO), RFC 7323 (Window Scale)
- Cardwell et al., *BBR: Congestion-Based Congestion Control*, ACM Queue, 2016
- Intel 8254x 1000BASE-T Software Developer's Manual (E1000)
- MIT 6.S081 / xv6-riscv (<https://github.com/mit-pdos/xv6-riscv>)
