# TIẾN TRÌNH TUẦN 7 - NGUYỄN VŨ HIỆP (MSSV: 20233392)
## Báo Cáo Triển Khai: Hạ Tầng Telemetry `mbuf` / `E1000` / `ARP` / `RTO` (O(1) `NETAUDIT_FAST`) & Giám Sát Trực Quan `memaudit -w` / `-j`

* **Người thực hiện:** Nguyễn Vũ Hiệp - MSSV: 20233392
* **Tuần:** Tuần 7 (Week 7)
* **Repository:** Minimal_TCP_HTTP_Server (xv6-riscv 64-bit)

---

## 1. Mục Tiêu Kỹ Thuật Tuần 7

Theo lộ trình phối hợp Tuần 7 (`plans/weeks/week_7.md`, `plans/members/member_1_tv1.md`), nhiệm vụ trọng tâm của Thành viên 1 là xây dựng **hạ tầng telemetry L2/L3 & bộ đệm `mbuf` thời gian thực** (độ phân giải mili-giây, chi phí khóa O(1)) và **nâng cấp tiện ích `memaudit`** phục vụ cả console trực quan lẫn Live Web Dashboard (`GET /api/metrics`):

1. **Mở rộng Telemetry Tầng L2/L3 & Bộ Đệm (`kernel/net.h`, `kernel/mbuf.c`, `kernel/e1000.c`, `kernel/arp.c`, `kernel/tcp_timer.c`, `kernel/tcp.c`, `kernel/sysnet.c`):**
   - Bổ sung vào `struct net_audit` các bộ đếm tích lũy và watermark thời gian thực: `ts_us`, `tx_bytes`, `rx_bytes`, `rx_ring_peak`, `tx_inflight_max`, `arp_resolve_count`, `arp_miss_count`, `rto_backoff_count`.
   - Bổ sung cờ **`NETAUDIT_FAST` (`0x2`)** cho syscall `SYS_memaudit` (`#34`) để đọc nhanh O(1) với thời gian giữ spinlock cực ngắn khi Web Dashboard hoặc `memaudit -w` polling liên tục ở chu kỳ `300 ms`, đảm bảo không gây nghẽn ngắt E1000 (`rx_nombuf = 0`) hay làm nhiễu phép đo RTT TCP.
2. **Nâng cấp `user/memaudit.c` thành Màn Hình Giám Sát Trực Quan (`-w` / `-j`):**
   - Chế độ **`memaudit -w`** (và `-W`, `-n`, `-i`, `-C`): tự động polling chu kỳ `300 ms` (`3 ticks`), vẽ 5 thanh phân bố `512 mbuf` (`FREE`, `RX_RNG`, `TX/RTX`, `OOO`, `ARP`) bằng màu ANSI theo ngưỡng cảnh báo (**Xanh lá** `> 50%`, **Vàng** `20%–50%`, **Đỏ** `< 20%` hoặc rò rỉ/zombie), kèm tính delta tức thời `TX/RX KB/s`, `+tx_drop_sim`, `+rto_backoff`.
   - Chế độ **`memaudit -j`** và **`memaudit -w -j`**: xuất JSON/NDJSON gọn qua bộ đệm gom lô `2 KB` (1 lần `write()` mỗi khung hình, tránh nghẽn UART), tương thích trực tiếp với hợp đồng `GET /api/metrics` và kịch bản kiểm thử tự động.
   - Giữ tương thích ngược **100%** với toàn bộ cờ Tuần 6 (`memaudit -w <giây>`, `memaudit -f`, `memaudit -k`).
3. **Kịch bản Demo Trực Quan Mất Gói Động (`setloss 0 -> 10 -> 20 -> 0`) & Kiểm Thử Không Hồi Quy (`tests/tcp/test_week7_tv1_telemetry.py`):**
   - Chứng minh chi phí polling `300 ms` bằng 0 (`rx_nombuf = 0`), phản ứng tức thời của thanh `TX/RTX` và `tx_drop_sim` khi chuyển mức mất gói động kèm 8 kết nối đồng thời, và hồi phục tuyệt đối `480/512 free`, `accounted = 512/512`, `leaked = 0`, `zombie = 0`.

---

## 2. Chi Tiết Triển Khai Kỹ Thuật

### 2.1. Mở rộng `struct net_audit` và Đường Đọc Nhanh O(1) `NETAUDIT_FAST`

1. **Các trường telemetry mới (đồng bộ giữa `kernel/net.h` và `user/user.h`):**
   ```c
   // tuan 7 (TV1): telemetry thoi gian thuc L2/L3 & watermark cho Live Dashboard
   uint64 ts_us;             // moc thoi gian microsecond (hwclock_now_us) luc chup
   uint64 tx_bytes;          // tong byte da truyen xuong card e1000
   uint64 rx_bytes;          // tong byte da nhan tu card e1000
   int    rx_ring_peak;      // so descriptor rx cho xu ly dong thoi lon nhat (0..32)
   int    tx_inflight_max;   // dinh so slot tx in-flight cao nhat (0..31)
   uint   arp_resolve_count; // tong so lan phan giai arp (hit + miss)
   uint   arp_miss_count;    // so lan arp cache miss (phai gui arp request)
   uint   rto_backoff_count; // tong so lan kich hoat rto backoff (timeout)
   ```
2. **Tối ưu đường đọc O(1) cho polling 300ms (`#define NETAUDIT_FAST 0x2`):**
   - **`kernel/mbuf.c` (`mbuf_audit(a, fast)`):** Khi `fast != 0`, chỉ giữ `mbuf_pool.lock` trong ~10 câu lệnh để đọc trực tiếp `mbuf_free_count`, `min_free`, `alloc_fail`, `wait_sleeps`, `double_free` thay vì duyệt `free_list` 512 nút và quét mảng `mbufs[512]`. Chế độ mặc định (`fast == 0`) vẫn thực hiện đầy đủ kiểm toán 3 chiều của Tuần 6.
   - **`kernel/e1000.c` (`e1000_audit(a, fast)`):**
     - Ghi nhận `tx_bytes += m->len` trong `e1000_transmit()`, `rx_bytes += pkt_len` và đỉnh burst `rx_ring_peak` (từ `RDH`/`RDT` và số gói rút trong một lượt ngắt `batch`, chặn trong `[0, 32]`) trong `e1000_recv()`.
     - Khi `fast != 0`, đọc O(1) trực tiếp `rx_ring_inited` (`32`), `tx_inflight` và `e1000_stats` mà không quét 64 descriptor hay gọi `mbuffree()` trong `e1000_lock`.
   - **`kernel/arp.c` (`arp_audit(a, fast)`):** Bổ sung `resolve_count` (tăng mỗi lần gọi `arp_resolve()`) và `miss_count` (tăng khi tra cứu miss phải gửi ARP Request). Bảng ARP cố định 16 slot nên đọc luôn là O(1).
   - **`kernel/tcp_timer.c` & `kernel/tcp.c`:**
     - Bổ sung bộ đếm toàn cục lock-free O(1) `rto_backoff_total` bằng lệnh nguyên tử RISC-V `__sync_fetch_and_add` (`amoadd.w`) qua `tcp_timer_record_backoff()` (gọi tại nhánh backoff của `tcp_timer_process()`) và `tcp_timer_backoff_count()`.
     - Trong `tcp_scan_pool(a, fsm, fast)`, khi `fast != 0`, bỏ qua các PCB đang nằm trong `tcp_mgr.free_list` để tránh khóa/mở khóa không cần thiết trên ~30 PCB rảnh.
   - **`kernel/sysnet.c` (`net_audit_print`):** Bổ sung dòng `[memaudit] telemetry:` cho `memaudit -k` đồng thời giữ nguyên toàn bộ định dạng cũ.

### 2.2. Nâng cấp `user/memaudit.c` (ANSI Watchdog `-w` & Compact JSON `-j`)

* **Gom lô bộ đệm xuất (`struct ob`, 2 KB tĩnh):** Toàn bộ một khung hình ANSI hoặc một dòng JSON được định dạng vào bộ đệm tĩnh rồi đẩy ra bằng đúng một lời gọi `write(1, ...)`, tránh cấp phát mảng lớn trên stack `4 KB` của xv6 và loại bỏ độ trễ do `printf()` gọi `write()` từng ký tự qua UART.
* **Phân tách cú pháp tương thích ngược hoàn toàn:**
  - `memaudit -w` / `memaudit -w -n <N>` / `memaudit -w -i <ticks>` / `memaudit -W [N]`: chế độ giám sát trực quan liên tục (mặc định chu kỳ `3 ticks = 300 ms`, dùng `NETAUDIT_FAST` cho các khung giữa và kiểm toán đầy đủ ở khung cuối).
  - `memaudit -j` và `memaudit -w -j`: xuất JSON / NDJSON chuẩn (kèm tốc độ delta `tx_kbps`, `rx_kbps`, `tx_drop_delta`, `rto_backoff_delta` tính bằng số nguyên 64-bit).
  - `memaudit -w <giây>` (khi tham số kế tiếp là số nguyên dương) và `memaudit -q <giây>`: giữ nguyên hành vi chờ trạng thái nghỉ của Tuần 6 (`tests/test_week6_zero_leak.py` không cần chỉnh sửa).

---

## 3. Kết Quả Thực Nghiệm & Trực Quan Hóa Tuần 7

Môi trường: QEMU `virt` (`-smp 3`, `128 MB RAM`), Intel E1000, biên dịch sạch 100% với `-Wall -Werror`.

### 3.1. Màn Hình Giám Sát Trực Quan `memaudit -w` (Chụp Thực Tế Trên Console xv6)

Khi chạy `memaudit -w -C -n 5 -i 3` song song với tải `largefile.bin` (1 MB) ở `setloss 10`:

```text
[memaudit -w] Frame 2 | Loss: 10% | Accounted: 511/512 | Min Free: 429 | LEAK: 1 (ACTIVE)
  FREE   [██████████████████████████████░░] 478/512 ( 93.4%)
  RX_RNG [██░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░]  32/512 (  6.3%)
  TX/RTX [█░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░]   1/512 (  0.2%)
  OOO    [░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░]   0/512 (  0.0%)
  ARP    [░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░]   0/512 (  0.0%)
NIC  : TX 2238 KB/s (6500 pkts, 9360352 B) | RX 92 KB/s (6517 pkts, 392114 B)
DROP : loss_sim=1088 (+34) | tx_full=0 | rx_nombuf=0 | rx_peak=32/32 | tx_peak=1/32
L3/4 : arp_valid=1 arp_res=7586 arp_miss=1 | rto_backoff=14 (+0)
TCP  : pcb_free=30/32 listen=1 conns=1 tw=0 zombie=0 | rtx=0 ooo=0

[memaudit -w] Frame 3 | Loss: 10% | Accounted: 512/512 | Min Free: 429 | LEAK: 0 (PASS)
  FREE   [██████████████████████████████░░] 480/512 ( 93.8%)
  RX_RNG [██░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░]  32/512 (  6.3%)
  TX/RTX [░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░]   0/512 (  0.0%)
  OOO    [░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░]   0/512 (  0.0%)
  ARP    [░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░]   0/512 (  0.0%)
NIC  : TX 1559 KB/s (6833 pkts, 9841710 B) | RX 64 KB/s (6850 pkts, 412094 B)
DROP : loss_sim=1136 (+48) | tx_full=0 | rx_nombuf=0 | rx_peak=32/32 | tx_peak=1/32
L3/4 : arp_valid=1 arp_res=7967 arp_miss=1 | rto_backoff=14 (+0)
TCP  : pcb_free=31/32 listen=1 conns=0 tw=0 zombie=0 | rtx=0 ooo=0
```

### 3.2. Kết Quả Kiểm Thử Tự Động `tests/tcp/test_week7_tv1_telemetry.py --save-doc`

```text
1. Boot JSON audit (memaudit -j):
  PASS: total=512 free=480 rx=32 accounted=512 leaked=0 ts_us=2499150
2. KPI Polling Overhead (loss 10%, 1 MB, TAT vs BAT memaudit 300ms):
  PASS: khong polling=0.73s | co polling 300ms=0.60s | samples=20/20 | rx_nombuf=0
3. Kich ban mat goi dong (setloss 0 -> 10 -> 20 [8 clients] -> 0) + stream 300ms:
  3a. loss 0%  (1 MB)      : OK (0.47s)
  3b. loss 10% (1 MB)      : OK (0.65s)
  3c. loss 20% (8 clients) : OK (8/8 trong 1.24s)
4. Live ANSI Watchdog (memaudit -w -C -n 5 -i 3):
  PASS: memaudit -w hien thi day du mau ANSI, thanh 512 mbuf & L2/L3 telemetry
5. Kiem toan cuoi Zero-Leak (memaudit -f -q 60 -j):
  PASS: free=480/512 walk=480 accounted=512/512 leaked=0 zombie=0
        tx_bytes=9840434 rx_bytes=412034 tx_drop_sim=1136 rx_peak=27/32 tx_peak=1/32
        arp_res=7969 arp_miss=1 rto_backoff=13 min_free_seen=459 max_tx_rtx=19 peak_tx_kbps=4533

ALL WEEK 7 TV1 TELEMETRY TESTS PASSED
```

### 3.3. Biểu Đồ Biến Thiên `512 mbuf` & E1000 Telemetry Qua Kịch Bản `setloss 0% -> 10% -> 20% -> 0%`

Chuỗi dữ liệu 300ms được lưu tại [`memaudit_timeseries.json`](memaudit_timeseries.json) và trực quan hóa 2 khung (trên: phân bố 512 `mbuf` & ngưỡng `min_free`; dưới: băng thông tức thời `TX KB/s` & số gói bị drop tích lũy `tx_drop_sim`):

![Bieu do bien thien 512 mbuf va E1000 telemetry theo kich ban setloss dong](mbuf_telemetry_loss_trigger.png)

* **Nhận xét từ biểu đồ:**
  - Khi `setloss 0%` (`0.0s – 2.1s`): `TX KB/s` đạt đỉnh ~`2,270 KB/s`, đường `tx_drop_sim` phẳng hoàn toàn (0 gói rơi thêm).
  - Khi bật động `setloss 10%` (`2.1s – 3.6s`): `tx_drop_sim` tăng ngay lập tức theo bậc thang trong khi `mbuf_free` giữ ổn định gần mức nền `480/512`.
  - Khi bật `setloss 20%` kèm 8 client song song (`3.6s – 5.2s`): `TX + RTX` giãn ra (đỉnh `19–45` mbuf), `mbuf_free` hạ xuống `459/512` (`min_free` toàn phiên `429–433/512`), băng thông tổng đạt đỉnh **`4,533 KB/s`**, `tx_drop_sim` leo dốc liên tục.
  - Ngay khi chuyển về `setloss 0%` và đóng kết nối (`> 5.2s`): `TX + RTX` lập tức rút về `0`, `mbuf_free` hồi phục nguyên vẹn **`480/512`**, `accounted = 512/512`, `leaked = 0`, `zombie = 0`, `rx_nombuf = 0`.

### 3.4. Kiểm Thử Hồi Quy Toàn Hệ Thống (Week 7 DoD #4)

1. **`python3 tests/test_week6_zero_leak.py --quick`:** **7/7 biên bản PASS** (`20% / 30% / 50% loss`, `client abort`, `8 clients song song`, `leaked = 0`, `zombie = 0`, `min_free = 431/512`).
2. **`python3 tests/run_tests.py` (toàn bộ 10/10 suite):** **100% PASS**:
   - `tests/tcp/test_state.py`: **6/6 PASS**
   - `tests/tcp/test_edge_cases.py`: **5/5 PASS** (`leaked = 0`, `zombie = 0`)
   - `tests/http/test_http11.py`: **5/5 PASS**
   - `tests/http/test_sendfile.py`: **3/3 PASS** (`0.48s`)
   - `tests/http/test_ab_stress.py`: **3/3 PASS** (`200/200 reqs`, tiết kiệm `57.2%` CPU, `leaked = 0`)
   - `tests/tcp/test_bbr.py`: **PASS** (BBR nhanh gấp `4.26x` Reno tại loss 10%)
   - `tests/tcp/test_hwclock.py`: **PASS** (`0.45s`)
   - `tests/tcp/test_stress.py`: **15/15 PASS** (`free = 480/512`)
   - `tests/tcp/test_week7_telemetry.py` (TV2): **PASS** (`ring = 256`, `leaked = 0`, `zombie = 0`)
   - `tests/tcp/test_week7_tv1_telemetry.py` (TV1): **PASS** (`rx_nombuf = 0`, `leaked = 0`, `zombie = 0`)

---

## 4. Nghiệm Thu KPI Tuần 7 Của TV1

| Hạng mục KPI | Chỉ tiêu kế hoạch | Kết quả thực tế | Trạng thái |
| :--- | :--- | :--- | :---: |
| **Polling Overhead** | Đọc `memaudit()` chu kỳ 300ms không gây mất gói giả tạo (`rx_nombuf = 0`) | Tải 1 MB (loss 10%): không polling `0.73s` vs có polling 300ms (`NETAUDIT_FAST`) `0.60s`, `samples = 20/20`, `rx_nombuf = 0` | ✅ Đạt 100% |
| **Thanh màu `memaudit -w`** | Hiển thị đủ 512 buffers, đổi màu đúng ngưỡng, tổng khớp 100% | Hiển thị đầy đủ 5 thanh màu ANSI (`FREE`, `RX_RNG`, `TX/RTX`, `OOO`, `ARP`) + delta L2/L3 + `Accounted: 512/512` | ✅ Đạt 100% |
| **Zero-Leak Sau Stress Động** | Chuyển `setloss 20 -> 0` & đóng kết nối: `leaked = 0`, `mbuf_free = 480/512` | Hồi phục 100%: `free = 480/512`, `walk = 480`, `accounted = 512/512`, `leaked = 0`, `zombie = 0`, `arp_miss = 1`, `rto_backoff = 13` | ✅ Đạt 100% |
| **Không Hồi Quy** | Pass 100% bộ test Tuần 1–7 | Pass 10/10 suite trong `tests/run_tests.py` và 7/7 pha `tests/test_week6_zero_leak.py` | ✅ Đạt 100% |

---

## 5. Danh Sách Tệp Thay Đổi Trong Tuần 7 (TV1)

| Tệp | Thay đổi |
| :--- | :--- |
| `kernel/net.h`, `user/user.h` | Mở rộng `struct net_audit` với `ts_us`, `tx_bytes`, `rx_bytes`, `rx_ring_peak`, `tx_inflight_max`, `arp_resolve_count`, `arp_miss_count`, `rto_backoff_count`; thêm cờ `NETAUDIT_FAST` (`0x2`) và API `tcp_timer_record_backoff()` / `tcp_timer_backoff_count()` |
| `kernel/mbuf.c` | Tối ưu `mbuf_audit(a, fast)` hỗ trợ đường đọc nhanh O(1) không duyệt 512 phần tử khi `NETAUDIT_FAST` được bật |
| `kernel/e1000.c` | Ghi nhận `tx_bytes`, `rx_bytes`, `rx_ring_peak` và tối ưu `e1000_audit(a, fast)` O(1) cho polling 300ms |
| `kernel/arp.c` | Bổ sung bộ đếm `arp_resolve_count` và `arp_miss_count` trong `arp_resolve()` và xuất qua `arp_audit()` |
| `kernel/tcp_timer.c` | Bổ sung bộ đếm lock-free O(1) `rto_backoff_total` dùng nguyên tử RISC-V `__sync_fetch_and_add` |
| `kernel/tcp.c` | Gọi `tcp_timer_record_backoff()` khi timeout backoff; tối ưu `tcp_scan_pool()` bỏ qua PCB rảnh khi `NETAUDIT_FAST`; ghi dấu thời gian `ts_us` trong `net_audit_collect()` |
| `kernel/sysnet.c` | Bổ sung dòng `[memaudit] telemetry:` trong `net_audit_print()` (`memaudit -k`) |
| `user/memaudit.c` | Nâng cấp chế độ giám sát trực quan ANSI (`-w`, `-W`, `-n`, `-i`, `-C`) vẽ 5 thanh màu `512 mbuf` + delta L2/L3, chế độ JSON/NDJSON (`-j`, `-w -j`) gom lô `2 KB`, giữ tương thích ngược `memaudit -w <giây>` |
| `tests/tcp/test_week7_tv1_telemetry.py`, `tests/run_tests.py` | Bổ sung kịch bản kiểm thử tự động Tuần 7 cho TV1 (polling overhead, `setloss 0 -> 10 -> 20 -> 0` + 8 clients, ANSI watchdog, zero-leak, vẽ biểu đồ PNG) và đăng ký vào runner trung tâm |
| `doc/week_7/Nguyễn Vũ Hiệp - 20233392.md`, `doc/week_7/memaudit_timeseries.json`, `doc/week_7/mbuf_telemetry_loss_trigger.png` | Hoàn thiện báo cáo Tuần 7 TV1 kèm dữ liệu chuỗi thời gian và biểu đồ trực quan |
