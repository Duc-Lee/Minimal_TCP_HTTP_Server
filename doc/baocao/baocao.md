# <p align="center">PROGRESS REPORT</p>

**Course:** Operating Systems - 20252  
**Project No:** 26130  
**Project title:** Minimal TCP and an HTTP server  
**Design thinking page:** Figma  
**Task management page:** Trello  
**Members:**  
1. Phùng Huy Hoàng - 20233414  
2. Nguyễn Vũ Hiệp - 20233392  
3. Lê Anh Đức - 20233324  
**Reported working period:**  
from: 29/11/2026 to: 06/12/2026 (Tuần 7)

---

## Summary of latest progress

Trong Tuần 7, nhóm hoàn thiện lớp **Telemetry thời gian thực & Trực quan hóa** phục vụ demo:
1. **Phùng Huy Hoàng (TV2):** Ring buffer `256` sự kiện `cwnd`/FSM (`SYS_tcpevents`), `netstat -e/-j/-E`, nâng cấp `plot_cwnd.py` (`--compare` Basic/Reno/BBR, tô nền pha BBR, `--live`, `visual_report.html`).
2. **Nguyễn Vũ Hiệp (TV1):** Mở rộng telemetry L2/L3 đọc nhanh O(1) (`NETAUDIT_FAST`), nâng cấp `memaudit -w/-j` (ANSI & JSON), kiểm chứng mất gói động `0% -> 10% -> 20% -> 0%` (`rx_nombuf = 0`, `leaked = 0`).
3. **Lê Anh Đức (TV3):** Bổ sung `/api/metrics` & `/api/events` trên `httpd.c`, Live Web Dashboard 4 panel offline (`index.html`), `tcptrace` màu ANSI + sparkline, nâng cấp 4 script demo và test `test_web_telemetry.py`.

Tiến độ: Đạt **100%** kế hoạch Tuần 7, sẵn sàng bảo vệ đồ án.

---

## Review of technical activities

* **Activity 1 — Kernel Event Ring Buffer `SYS_tcpevents`, Thống kê 11 trạng thái FSM & Trực quan hóa đa thuật toán (Hoàng):**  
  Cài đặt vòng đệm tròn `256` phần tử `struct tcp_event` (40 B) dùng leaf lock `tcp_ev_ring.lock` không gọi `kalloc()`/`printk()` trong khi giữ khóa; copy theo lô qua 1 trang bounce buffer `kalloc()` trong `sys_tcpevents()` tránh tràn stack kernel 4 KB. Gom logic duyệt pool PCB vào `tcp_scan_pool()` dùng chung cho `tcp_audit()` và `tcp_get_fsm_counts()`, nâng cấp `netstat -e/-j/-E` và `scripts/plot_cwnd.py` (`--compare`, tô nền pha BBR, `--live`, `--html`).

* **Activity 2 — Telemetry L2/L3 O(1) `NETAUDIT_FAST` & Màn hình giám sát `memaudit -w` / `-j` (Hiệp):**  
  Tối ưu đường đọc `NETAUDIT_FAST` (`0x2`) bỏ qua quét 512 nút `mbuf`, bỏ quét 64 descriptor E1000 và bỏ khóa PCB rảnh để thời gian giữ spinlock đạt O(1) khi polling mỗi 300 ms. Bổ sung bộ đếm nguyên tử RISC-V `__sync_fetch_and_add` cho `rto_backoff_total`, cập nhật `memaudit -w` vẽ 5 thanh màu ANSI phân bố `512 mbuf` kèm delta băng thông L2/L3 và chế độ `-j` xuất NDJSON qua buffer 2 KB.

* **Activity 3 — HTTP Telemetry API `/api/metrics`, Live Web Dashboard 4 Panel, `tcptrace` ANSI & Visual Demo (Đức):**  
  Tích hợp `memaudit(&au, NETAUDIT_FAST)`, `netstat()`, `tcpevents()`, `get_cc()`, `get_loss_rate()`, `cpucycles()` vào `user/httpd.c` (đặt buffer lớn trên BSS tránh tràn stack 4 KB của xv6, nâng `MAX_REQ_PER_CONN = 512` chống rác `TIME_WAIT` khi poll 350 ms). Thiết kế giao diện `user/index.html` (18.6 KB) nhúng trực tiếp vào `fs.img` hiển thị 4 panel thời gian thực, nâng cấp `user/tcptrace.c` với màu ANSI và sparkline `▁▂▃▄▅▆▇█`, cập nhật `demo1..demo4.sh` hỗ trợ xuất biểu đồ PNG/HTML và cờ `--no-open`.

---

## Personal contribution

* **Phùng Huy Hoàng - 20233414:** Syscall `SYS_tcpevents` (`#36`), ring buffer `256` sự kiện `cwnd`, thống kê 11 trạng thái TCP FSM, CLI `netstat -e/-j/-E`, nâng cấp `scripts/plot_cwnd.py` (`--compare`, tô pha BBR, `--live`, `--html`) và kiểm thử `test_week7_telemetry.py`.  
  *Output:* `kernel/tcp_cc.c`, `kernel/tcp.c`, `kernel/sysnet.c`, `kernel/net.h`, `user/netstat.c`, `scripts/plot_cwnd.py`, `tests/tcp/test_week7_telemetry.py`, `doc/week_7/Phùng Huy Hoàng - 20233414.md`.

* **Nguyễn Vũ Hiệp - 20233392:** Mở rộng `struct net_audit` với các chỉ số L2/L3, chế độ đọc O(1) `NETAUDIT_FAST`, bộ đếm lock-free `rto_backoff_total`, nâng cấp `user/memaudit.c` (`-w` ANSI watchdog & `-j` JSON/NDJSON), kiểm thử mất gói động `test_week7_tv1_telemetry.py`.  
  *Output:* `kernel/net.h`, `kernel/mbuf.c`, `kernel/e1000.c`, `kernel/arp.c`, `kernel/tcp_timer.c`, `kernel/tcp.c`, `kernel/sysnet.c`, `user/memaudit.c`, `tests/tcp/test_week7_tv1_telemetry.py`, `doc/week_7/Nguyễn Vũ Hiệp - 20233392.md`.

* **Lê Anh Đức - 20233324:** API JSON `GET /api/metrics` & `GET /api/events` trên `httpd.c` (dùng `NETAUDIT_FAST` & Keep-Alive), Live Web Monitoring Dashboard 4 panel offline trên `user/index.html`, nâng cấp `user/tcptrace.c` màu ANSI + sparkline 20 mẫu, chế độ trực quan hóa 4 script demo và bộ kiểm thử `test_web_telemetry.py`.  
  *Output:* `user/httpd.c`, `user/index.html`, `user/tcptrace.c`, `scripts/demo1..demo4.sh`, `tests/http/test_web_telemetry.py`, `tests/run_tests.py`, `doc/week_7/Lê Anh Đức - 20233324.md`.

---

## Developed code review

### a. Algorithmic development
* **Leaf-Lock Ring Buffer & Batch Bounce Copy (Hoàng):** Tách khóa `tcp_ev_ring.lock` thành leaf lock thuần túy tránh đảo thứ tự khóa với `tcp_mgr.lock` / `pcb->lock`; `sys_tcpevents()` dùng duy nhất 1 trang `kalloc()` truyền từng lô `102` sự kiện qua `either_copyout()`, đảm bảo không tràn stack kernel và giữ nguyên tính đơn điệu theo `seq`.
* **Kiểm toán O(1) `NETAUDIT_FAST` & Gom lô UART (Hiệp):** Giảm độ phức tạp đọc telemetry từ $O(N_{\text{mbuf}} + N_{\text{desc}} + N_{\text{pcb}})$ xuống $O(1)$ cho chu kỳ polling 300 ms, kết hợp xuất gom lô `2 KB` bằng 1 lần `write(1, ...)` loại bỏ tình trạng `printf()` từng byte làm tắc UART.
* **Keep-Alive Telemetry Polling & BSS Buffering (Đức):** Duy trì 1 kết nối HTTP/1.1 Keep-Alive (`MAX_REQ_PER_CONN = 512`, `Cache-Control: no-store`) khi trình duyệt poll `/api/metrics` mỗi 350 ms để không tạo bão `TIME_WAIT` PCB; đưa toàn bộ bộ đệm JSON (`36 KB`) và `tcptrace` sang vùng nhớ tĩnh BSS giữ an toàn cho giới hạn user stack `4 KB` của xv6.

### b. Source code enhanced and/or revised
* `kernel/syscall.h`, `kernel/syscall.c`, `kernel/net.h`, `kernel/tcp_cc.c`, `kernel/tcp.c`, `kernel/sysnet.c`, `user/usys.pl`, `user/user.h`: Syscall `SYS_tcpevents` (`#36`), `struct tcp_event`, `struct tcp_fsm_counts`, mở rộng `struct net_audit` và cờ `NETAUDIT_FAST` (`0x2`).
* `kernel/mbuf.c`, `kernel/e1000.c`, `kernel/arp.c`, `kernel/tcp_timer.c`, `user/memaudit.c`, `user/netstat.c`: Đường đọc O(1) L2/L3, bộ đếm nguyên tử `rto_backoff_total`, watchdog ANSI `-w`, JSON `-j`, bảng sự kiện `netstat -e` và selftest `netstat -E`.
* `user/httpd.c`, `user/index.html`, `user/tcptrace.c`: Route `/api/metrics`, `/api/events`, tham số `?rw=1`, Live Dashboard 4 panel HTML5 Canvas 100% offline, `tcptrace` màu ANSI + sparkline 20 mẫu.
* `scripts/plot_cwnd.py`, `scripts/demo1..demo4.sh`, `tests/tcp/test_week7_telemetry.py`, `tests/tcp/test_week7_tv1_telemetry.py`, `tests/http/test_web_telemetry.py`, `tests/run_tests.py`: Trực quan hóa đa thuật toán, báo cáo HTML tương tác, xuất biểu đồ PNG tự động trong demo và kiểm thử hồi quy toàn phần.

### c. Testing result
* **Telemetry Kernel Ring Buffer & So sánh 3 thuật toán (`test_week7_telemetry.py --full`, Hoàng):** `netstat -E` pass (`ring=256 wrapped 300->256`), tải 1 MB ở loss 10%: Basic timeout (`20.02s`, `127,400 B`), Reno `3.61s` (`283.7 KB/s`), BBR **`1.88s`** (`544.9 KB/s`), thu đủ `256/256` sự kiện (`total_recorded = 730`), `memaudit: leaked = 0`, xuất đủ 3 ảnh PNG và `visual_report.html`.
* **Telemetry L2/L3 O(1) & Mất gói động (`test_week7_tv1_telemetry.py --save-doc`, Hiệp):** Polling 300 ms với `NETAUDIT_FAST` không gây rơi gói (`rx_nombuf = 0`, tải 1 MB ở loss 10%: không polling `0.74s` vs có polling `0.60s`), vượt qua chuyển mức mất gói động `0% -> 10% -> 20% [8 clients] -> 0%`, kiểm toán cuối `free = 480/512`, `accounted = 512/512`, `leaked = 0`, `zombie = 0`.
* **Web Telemetry, Live Dashboard, `tcptrace` & 4 Demo (`test_web_telemetry.py`, `demo1..demo4.sh`, Đức):**
  - `test_web_telemetry.py`: **5/5 PASS** (`index.html` 18,623 B, `40/40` lượt poll `/api/metrics` Keep-Alive `free = 480/512`, `sendfile` tiết kiệm **51.6%** chu kỳ CPU so với `?rw=1`, `/api/events` parse chuẩn `plot_cwnd.py`, `tcptrace` ANSI + `memaudit leaked = 0, zombie = 0`).
  - `demo1..demo4.sh`: `demo1` tải 1 MB loss 10% trong `0.96s` (`1070.8 KB/s`, SHA-256 khớp 100%, `leaked = 0`); `demo2` BBR `0.63s` (`1627.6 KB/s`) nhanh gấp **4.83x** Reno `3.04s` (`336.6 KB/s`) và xuất `demo2_reno_vs_bbr.png`; `demo3` `sys_sendfile` (`1238.30 M cycles`, `1 syscall`) tiết kiệm **49.2%** chu kỳ CPU so với `read()+write()` (`2438.21 M cycles`, `4096 syscalls`) và xuất `demo3_sendfile_chart.png`; `demo4` vượt qua `ab -n 200 -c 8` (`2.599s`, 0 lỗi) và `ab -n 200 -c 50` (`6.106s`, 0 lỗi, `512/512 mbuf`).

---

## TODO

### a) List of remaining issues
* Toàn bộ chức năng cốt lõi, telemetry kernel, giao diện Live Web Monitoring Dashboard và bộ 4 script demo trực quan đã hoàn thiện, biên dịch sạch dưới `-Wall -Werror` và kiểm chứng zero-leak `512/512 mbuf`.

### b) List of tasks to carry out in the next period (Tổng duyệt bảo vệ đồ án)
* **Cả nhóm (Hoàng, Hiệp, Đức):** Tổng duyệt kịch bản trình diễn trực tiếp trên 2 màn hình: một bên console xv6 chạy `tcptrace` / `memaudit -w`, một bên trình duyệt mở Live Web Dashboard (`http://127.0.0.1:20080/`) kết hợp chạy 4 script demo.
* **Hoàng, Hiệp, Đức:** Hoàn thiện slide báo cáo tổng kết và rà soát câu hỏi phản biện theo 3 tầng phụ trách (L2/L3 & Memory Audit — L4 TCP/Reno/BBR/Telemetry — VFS Socket, Zero-Copy `sendfile` & Web Dashboard).

### c) Milestone
Hoàn tất 100% mã nguồn, bộ trực quan hóa thời gian thực (Web Dashboard + TUI ANSI + biểu đồ PNG/HTML), bộ kiểm thử tự động và báo cáo Tuần 7; sẵn sàng bảo vệ đồ án cuối kỳ.

---

## Minh chứng kết quả thực nghiệm

### 1. Phùng Huy Hoàng (TV2) — Kernel Event Ring Buffer (`SYS_tcpevents`), So sánh Đa thuật toán & Tô nền Pha BBR

* **Kết quả chạy kiểm thử đầy đủ `python3 tests/tcp/test_week7_telemetry.py --full`:**
  Xác minh selftest vòng đệm kernel (`netstat -E: ok`), đối chiếu 3 thuật toán tại 10% loss (`Basic` timeout ở `20.02s` với `127,400 B`, `Reno` hoàn tất `3.61s` / `283.7 KB/s`, `BBR` hoàn tất `1.88s` / `544.9 KB/s`), đọc đủ `256/256` sự kiện (`total_recorded = 730`, `zombie = 0`, `memaudit: leaked = 0`) và xuất đầy đủ ảnh PNG + `visual_report.html`:

  ![Ket qua chay test_week7_telemetry.py --full cua TV2](<image_doang/image copy 2.png>)

* **Biểu đồ chồng đa thuật toán (`cwnd_compare_loss10.png`) và biểu đồ tô nền 4 pha BBR (`cwnd_bbr_phases_loss10.png`):**
  - Biểu đồ chồng thể hiện rõ sự đối lập giữa `Basic` (kẹt phẳng `22.4 KB` và liên tục RTO tới `>20s`), `TCP Reno` (dao động răng cưa ở mức thấp), và `Google BBR` (duy trì `cwnd` cao cùng tốc độ truyền trung vị `4,056 KB/s`, hoàn tất toàn bộ 1 MB chỉ sau `1.87s`).
  - Biểu đồ pha BBR làm nổi bật chu trình chuyển pha `STARTUP` (xanh lá) $\rightarrow$ `DRAIN` (vàng) $\rightarrow$ `PROBE_BW` (xanh dương), khôi phục 54 lần mất gói bằng `Fast Retransmit` mà không làm sụp đổ cửa sổ tắc nghẽn:

  ![Bieu do so sanh chong da thuat toan Basic vs Reno vs BBR tai loss 10%](<image_doang/image copy.png>)

  ![Bieu do cwnd Google BBR to nen cac pha tai loss 10%](image_doang/image.png)

---

### 2. Nguyễn Vũ Hiệp (TV1) — Telemetry L2/L3 O(1) (`NETAUDIT_FAST`), Watchdog `memaudit -w` & Mất gói Động

* **Kiểm thử tự động `test_week7_tv1_telemetry.py --save-doc` & Demo stress 8 kết nối đồng thời trên QEMU:**
  Chứng minh chi phí polling `300 ms` bằng `NETAUDIT_FAST` không làm ảnh hưởng truyền tải (`0.74s` khi tắt polling vs `0.60s` khi bật polling, `samples = 20/20`, `rx_nombuf = 0`), vượt qua toàn bộ chuỗi mất gói động `0% -> 10% -> 20% [8 clients]` và chốt biên bản `free = 480/512`, `accounted = 512/512`, `leaked = 0`, `zombie = 0`:

  ![Ket qua kiem thu test_week7_tv1_telemetry.py va chay stress 8 clients tren QEMU](image_hiep/image.png)

* **Biểu đồ biến thiên `512 mbuf` & E1000 Telemetry theo kịch bản mất gói động (`setloss 0% -> 10% -> 20% [8 clients] -> 0%`):**
  Khi chuyển mức mất gói động lên 20% kèm 8 kết nối song song (`3.5s – 5.8s`), băng thông `TX` đạt đỉnh `4,287 KB/s`, số gói drop mô phỏng tích lũy tăng rõ rệt và hàng đợi `TX + RTX` giãn ra tạm thời; ngay khi về `0%` loss, toàn bộ bộ đệm hồi phục sạch về `480/512 free` + `32/512 RX Ring` (`leaked = 0`):

  ![Bieu do bien thien 512 mbuf va E1000 telemetry theo kich ban setloss dong](<image_hiep/image copy.png>)

---

### 3. Lê Anh Đức (TV3) — Live Web Monitoring Dashboard (`/api/metrics`), `tcptrace` Màu ANSI & Bộ 4 Demo Trực Quan

* **Giao diện Live Web Monitoring Dashboard 100% Offline trên trình duyệt (`http://127.0.0.1:20280/`):**
  Chụp trực tiếp từ trình duyệt kết nối vào `httpd` chạy trên xv6 (BBR, `Loss Sim: 10%`, `Workers: 8`), hiển thị đồng bộ đủ 4 panel thời gian thực qua `GET /api/metrics`: đồ thị `cwnd`/`ssthresh` tô vùng pha BBR kèm marker `FastRetx`/`Timeout`, thanh kiểm toán `512 mbuf` (`480/512 free`, `32/512 RX Ring`, `LEAK: 0`), thông số `Delivery Rate` (`2,924 KB/s`, đỉnh `3,680 KB/s`), `RTT` (`187 us` / min `102 us`), `NIC TX/RX` (`22,556 / 22,568`, `Drop Sim: 2,490`, `NoMbuf: 0`), cùng phân bố TCP FSM và thanh so sánh chu kỳ CPU `sendfile()` vs `read() + write()`:

  ![Live Web Monitoring Dashboard 4 panel phuc vu truc tiep tu xv6 httpd](image_duc/dashboard_live.png)

* **Kiểm thử tự động Web Telemetry, `tcptrace` & Zero-Leak (`tests/http/test_web_telemetry.py`):**
  Chạy trực tiếp trên terminal vượt qua **5/5** bài kiểm thử: kiểm tra giao diện `index.html` (`18,623 bytes`), `40/40` lượt poll `/api/metrics` liên tục trên một kết nối HTTP/1.1 Keep-Alive (`free = 480/512`), đo so sánh `sendfile` (`1,208,837,050 cycles`) với `read/write` (`2,495,514,492 cycles`, tiết kiệm **51.6%**), endpoint `/api/events` (`64` sự kiện) và `tcptrace` màu ANSI kèm `memaudit` (`leaked = 0`, `zombie = 0`):

  ![Ket qua chay test_web_telemetry.py tren terminal](image_duc/image.png)

* **Biểu đồ tự động sinh ra từ `demo2_reno_vs_bbr.sh` và `demo3_sendfile_benchmark.sh`:**
  - `demo2` thu chuỗi sự kiện trực tiếp từ `/api/events?n=256` và gọi `plot_cwnd.py --compare`, ghi nhận **Google BBR** (`0.63s`, `1627.6 KB/s`) nhanh gấp **4.83x** so với **TCP Reno** (`3.04s`, `336.6 KB/s`) ở mức loss 10%.
  - `demo3` đo trung bình 3 lượt tải 1 MB bằng `rdcycle()` cho thấy Zero-Copy `sys_sendfile()` (`1238.30 M cycles`, `1 syscall`) **tiết kiệm 49.2% chu kỳ CPU** so với `read() + write()` truyền thống (`2438.21 M cycles`, `4096 syscalls`):

  ![Bieu do so sanh cwnd TCP Reno vs Google BBR sinh tu demo2](image_duc/demo2_reno_vs_bbr.png)

  ![Bieu do so sanh chu ky CPU sys_sendfile vs read/write sinh tu demo3](image_duc/demo3_sendfile_chart.png)
