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
from: 22/11/2026 to: 28/11/2026 (Tuần 6)

---

## Summary of latest progress

Sau Tuần 5 hoàn thiện Google BBR, đồng hồ `hwclock` microsecond và Zero-Copy `sys_sendfile`, hệ thống bước vào tuần cuối cùng trước bảo vệ với ba bài toán cần chốt dứt điểm:
* Chưa có cơ chế đối soát chủ động để chứng minh không rò rỉ `mbuf` / PCB mồ côi khi client ngắt kết nối đột ngột (`RST`) hoặc mạng rớt gói cực đoan (20% – 50%).
* Tầng giao vận TCP cần gia cố thêm các tình huống biên (gói tin dị dạng, giả mạo `ACK`, đóng đồng thời, bão kết nối `TIME_WAIT` vượt kích thước bảng 32 PCB).
* Cần mở rộng chịu tải đồng thời lên tới 50 kết nối từ ApacheBench (`ab`) và đóng gói bộ kịch bản Demo 1-Click phục vụ bảo vệ đồ án.

Trong Tuần 6, nhóm đã hoàn thành:
1. **Phùng Huy Hoàng (TV2):** Gia cố máy trạng thái TCP trước gói rác và tình huống biên (`CLOSING`, `TIME_WAIT` 2 MSL, tái sử dụng `TIME_WAIT` cũ nhất chống bão kết nối). Bổ sung chế độ baseline `CC_BASIC` (`setcc 2`) và benchmark 3 thế hệ `Basic / Reno / BBR` qua các mức mất gói 0%, 5%, 10%, 20% kèm xuất đồ thị `cwnd`.
2. **Nguyễn Vũ Hiệp (TV1):** Xây dựng hệ thống kiểm toán bộ nhớ mạng 4 tầng (`SYS_memaudit`, tiện ích `memaudit`), vá triệt để rò rỉ `retransmit_q` và Zombie PCB khi nhận `RST` hoặc chạm ngưỡng `MAX_BACKOFF`. Vượt qua bài Stress Test mất gói 20% – 30% – 50% với `0` rò rỉ bộ nhớ (`512/512 mbuf`).
3. **Lê Anh Đức (TV3):** Nâng cấp tầng Socket (`MAX_SOCKETS = 64`) và `httpd` (8 workers, `BACKLOG = 64`) vượt qua `ab -n 200 -c 50` đạt 100% thành công. Tối ưu `sys_sendfile` đọc trực tiếp `bread()` kèm bộ đếm chu kỳ thực thi `cpucycles()` (tiết kiệm **48.7%** chu kỳ CPU) và đóng gói bộ 4 script Demo 1-Click.

Tiến độ: Đạt **100%** kế hoạch 6 tuần, sẵn sàng bảo vệ đồ án.

---

## Review of technical activities

* **Activity 1 — Gia cố tình huống biên TCP FSM, Tái sử dụng `TIME_WAIT` & Benchmark 3 thế hệ (Hoàng):**  
  Chặn gói tin cụt / sai `data offset` (`hlen > m->len`), giới hạn miền `ACK` hợp lệ trong `(snd_una, snd_nxt]`, hoàn thiện nhánh `TCP_CLOSING` và `TCP_TIME_WAIT` phản hồi `FIN` truyền lại. Bổ sung `tcp_pcb_recycle_timewait_locked()` thu hồi PCB `TIME_WAIT` lâu nhất khi hết pool, tích hợp selftest `netstat -t` và chế độ `CC_BASIC` để đối chiếu khoa học với Reno và BBR.

* **Activity 2 — Kiểm toán bộ nhớ mạng `memaudit` & Khử rò rỉ dưới mất gói cực đoan (Hiệp):**  
  Thiết lập phương trình bảo toàn `NMBUF = 512` trên 6 tập rời nhau (`free + rx_ring + tx + arp + rtx + ooo = 512`), đối soát chéo 3 chiều (`mbuf_free_count`, duyệt `free_list`, quét `ref_cnt`). Vá rò rỉ `retransmit_q` khi nhận `RST`, tự động thu hồi PCB mồ côi (`pcb->sock == 0`) và tối ưu phục hồi Partial ACK sau RTO giúp tải 1 MB thành công ngay cả ở mức mất gói 20% – 30%.

* **Activity 3 — Stress Test 50 kết nối `ApacheBench`, Đo chu kỳ `cpucycles` & Bộ 4 Demo 1-Click (Đức):**  
  Nâng quy mô bảng socket lên 64, mở rộng `httpd` lên 8 workers và `BACKLOG = 64` loại bỏ hiện tượng nghẽn bước 3 bắt tay khi bắn tải dồn dập. Bổ sung syscall `SYS_cpucycles` (35) tính đúng chu kỳ tiến trình chạy trên hart, tối ưu `sys_sendfile` lưu đệm `fs_bmap()` đọc thẳng `bread()`, và hoàn thiện 4 kịch bản tự động `scripts/demo1..demo4.sh`.

---

## Personal contribution

* **Phùng Huy Hoàng - 20233414:** Gia cố biên FSM & `TIME_WAIT`, cơ chế tái sử dụng PCB `TIME_WAIT`, selftest kernel `netstat -t`, chế độ `CC_BASIC`, benchmark đa mức mất gói và xuất 3 biểu đồ PNG.  
  *Output:* `kernel/tcp_input.c`, `kernel/tcp.c`, `kernel/tcp_cc.c`, `scripts/plot_cwnd.py`, `tests/tcp/test_edge_cases.py`, `tests/tcp/test_week6_benchmark.py`.

* **Nguyễn Vũ Hiệp - 20233392:** Kiến trúc kiểm toán 4 tầng `net_audit_collect()`, syscall `SYS_memaudit` (34), công cụ `user/memaudit.c`, vá rò rỉ `retransmit_q` / Zombie PCB, kịch bản stress test mất gói 20% – 50%.  
  *Output:* `kernel/mbuf.c`, `kernel/e1000.c`, `kernel/arp.c`, `kernel/tcp.c`, `kernel/sysnet.c`, `user/memaudit.c`, `tests/test_week6_zero_leak.py`.

* **Lê Anh Đức - 20233324:** Mở rộng `sock.c` và `httpd` (8 workers, backlog 64) chịu tải 50 clients, bộ đếm `SYS_cpucycles` (35), tối ưu `sendfile` đọc trực tiếp `bread()` + `fs_bmap()`, bộ 4 script Demo 1-Click và test tự động HTTP stress.  
  *Output:* `kernel/sock.c`, `kernel/sendfile.c`, `kernel/fs.c`, `kernel/proc.c`, `user/httpd.c`, `scripts/demo1..demo4.sh`, `tests/http/test_ab_stress.py`.

---

## Developed code review

### a. Algorithmic development
* **Phương trình bảo toàn `mbuf` & Kiểm toán 3 chiều (Hiệp):** Đối soát đồng thời bộ đếm `mbuf_free_count`, số nút duyệt thực tế trên `free_list` và tổng `ref_cnt > 0` kết hợp kiểm đếm từng tầng (`rx_ring`, `tx_inflight`, `arp_pending`, `tcp_rtx`, `tcp_ooo`), phát hiện tức thời mọi rò rỉ bộ đệm hoặc Zombie PCB (`leaked = 0, zombie = 0`).
* **An toàn thứ tự khóa & Tái sử dụng `TIME_WAIT` LRU (Hoàng):** Chuẩn hóa một chiều khóa `tcp_mgr.lock -> pcb->lock` khi tiếp nhận kết nối và thu hồi `2 MSL`; tự động tái sử dụng PCB `TIME_WAIT` có `rto_deadline` cũ nhất khi pool 32 PCB đầy dưới bão kết nối ngắn.
* **Đo chu kỳ thực thi tiến trình & Zero-Copy Block Caching (Đức):** Tích lũy `p->cpu_cycles` quanh lệnh chuyển ngữ cảnh `swtch()` trong `scheduler()` để loại trừ thời gian `sleep()` chờ I/O; lưu nhớ cặp `(cached_bn, cached_addr)` trong `sys_sendfile` giúp giảm số lần duyệt cây Doubly-Indirect từ ~2,250 xuống đúng 1,024 lần cho tệp 1 MB.

### b. Source code enhanced and/or revised
* `kernel/net.h`, `kernel/mbuf.c`, `kernel/e1000.c`, `kernel/arp.c`, `kernel/sysnet.c`, `user/memaudit.c`: Cấu trúc `struct net_audit`, syscall `SYS_memaudit` (34) và CLI `memaudit` (`-w`, `-f`, `-k`).
* `kernel/tcp.c`, `kernel/tcp_input.c`, `kernel/tcp_cc.c`, `user/setcc.c`, `user/netstat.c`: Chặn gói rác/ACK giả mạo, vá leak `retransmit_q` khi nhận `RST`, tái sử dụng `TIME_WAIT`, hỗ trợ `CC_BASIC` (`setcc 2`) và `netstat -t`.
* `kernel/sock.c`, `kernel/sendfile.c`, `kernel/fs.c`, `kernel/proc.c`, `kernel/sysproc.c`, `user/httpd.c`: Bảng 64 socket, Pre-fork 8 workers, `BACKLOG = 64`, syscall `SYS_cpucycles` (35), tối ưu `bread()` trong `sendfile` và cờ `-r` / `-b` cho `httpd`.
* `scripts/demo1..demo4.sh`, `scripts/plot_cwnd.py`, `tests/`: Bộ 4 script Demo 1-Click, công cụ vẽ biểu đồ PNG/SVG và 8 suite kiểm thử tự động trong `tests/run_tests.py`.

### c. Testing result
* **Kiểm thử biên & `TIME_WAIT` (`test_edge_cases.py`):** 5/5 kịch bản pass (`netstat -t` 9 tình huống gói rác/FSM pass, cổng đóng trả `RST` trong `2.4 – 3.6 ms`, bão 40 kết nối thu hồi sạch `pcb_free = 31/32` sau `2 MSL`).
* **Benchmark 3 thế hệ (`test_week6_benchmark.py`):** Tải 1 MB tại loss 10%: Basic timeout (`>55s`), Reno `6.17s`, BBR **`1.54s`** (nhanh gấp **4.02x**); tại loss 20%: Reno `31.71s`, BBR **`1.73s`** (nhanh gấp **18.29x**).
* **Stress Test mất gói cực đoan & Zero-Leak (`test_week6_zero_leak.py`):** Vượt qua liên hoàn các mức loss 20% (`0.81 – 2.70s`), 30% (`12.08 – 12.55s`), 50% (`README`), client abort giữa chừng và 8 kết nối song song; **7/7** lần kiểm toán `memaudit` đạt `free = 480/512`, `accounted = 512/512`, `leaked = 0`, `zombie = 0`.
* **ApacheBench & Zero-Copy Benchmark (`demo1..demo4.sh`, `run_tests.py`):** `ab -n 200 -c 8` (`200/200`, `1.14s`) và `ab -n 200 -c 50` (`200/200`, `0` lỗi, `leaked = 0`); `sys_sendfile` giảm từ `4,096` xuống `1` syscall, tiết kiệm **48.7%** chu kỳ CPU; toàn bộ **8/8** suite trong `run_tests.py` đều pass.

---

## TODO

### a) List of remaining issues
* Toàn bộ các hạng mục kỹ thuật, kiểm thử chịu tải và khử rò rỉ bộ nhớ của kế hoạch 6 tuần đã được giải quyết hoàn chỉnh (không còn lỗi tồn đọng).

### b) List of tasks to carry out in the next period (Bảo vệ đồ án cuối kỳ)
* **Cả nhóm:** Tổng duyệt kịch bản trình diễn trực tiếp 2 màn hình (10 phút) kết hợp console xv6 (`tcptrace`, `memaudit`) và máy Host chạy 4 script Demo 1-Click.
* **Hoàng, Hiệp, Đức:** Rà soát slide thuyết trình và phân công trả lời câu hỏi phản biện theo từng tầng kiến trúc (L2/L3 & Memory — L4 TCP/Reno/BBR — VFS Socket, Filesystem 1 MB & HTTP Zero-Copy).

### c) Milestone
Hoàn thành 100% mã nguồn, bộ kiểm thử tự động, bộ Demo 1-Click và hồ sơ báo cáo; sẵn sàng bảo vệ đồ án môn Hệ điều hành.

---

## Minh chứng kết quả thực nghiệm

### 1. Phùng Huy Hoàng (TV2) — Gia cố biên FSM, Benchmark Basic / Reno / BBR & Đồ thị `cwnd`

* **Kiểm thử tình huống biên, hồi quy hệ thống & Benchmark đa mức mất gói (0%, 5%, 10%, 20%):**
  Tại mức mất gói 10% và 20%, TCP Cơ bản bị treo timeout (`>55s`), TCP Reno sụt giảm mạnh xuống `6.17s` (loss 10%) và `31.71s` (loss 20%) do liên tục cắt nửa `cwnd`, trong khi Google BBR giữ vững thời gian tải **1.54s** ở loss 10% (**4.02x**) và **1.73s** ở loss 20% (**18.29x**):

  | Tỷ lệ mất gói | TCP Cơ bản (`setcc 2`) | TCP Reno (`setcc 0`) | Google BBR (`setcc 1`) | Tốc độ BBR / Reno |
  | :---: | :---: | :---: | :---: | :---: |
  | **0%** | 2.28s (449 KB/s) | 2.28s (450 KB/s) | **1.93s (530 KB/s)** | 1.18x |
  | **5%** | 34.19s (30 KB/s) | 2.65s (386 KB/s) | **2.42s (423 KB/s)** | 1.10x |
  | **10%** | > 55s *(timeout)* | 6.17s (166 KB/s) | **1.54s (666 KB/s)** | **4.02x** |
  | **20%** | > 60s *(stall)* | 31.71s (32 KB/s) | **1.73s (590 KB/s)** | **18.29x** |

  ![Ket qua chay run_tests va test_edge_cases](<image_doang/image copy 2.png>)

  ![Ket qua stress test va benchmark da muc mat goi Tuan 6](image_doang/image.png)

* **Biểu đồ so sánh thời gian tải 1 MB và biến thiên `cwnd` thực tế ở mức mất gói 10%:**
  - Đồ thị **TCP Reno** thể hiện rõ chu kỳ răng cưa AIMD, liên tục sụt `ssthresh` về đáy `5,600 bytes` kèm nhiều điểm RTO Timeout (ô vuông tím).
  - Đồ thị **Google BBR** tăng nhanh ở pha `STARTUP` lên `44,800 bytes`, xả nhẹ ở `DRAIN` và duy trì nhịp sóng `PROBE_BW` ổn định quanh `30,800 – 40,600 bytes`, khôi phục gói rớt qua Fast Retransmit với **0 lần RTO Timeout**.

  ![Bieu do so sanh thoi gian tai 1 MB Basic vs Reno vs BBR](image_doang/bbr_vs_reno_chart.png)

  ![Bien thien cwnd Google BBR tai muc mat goi 10%](image_doang/cwnd_bbr_loss10.png)

  ![Bien thien cwnd TCP Reno tai muc mat goi 10%](image_doang/cwnd_reno_loss10.png)

---

### 2. Nguyễn Vũ Hiệp (TV1) — Kiểm toán bộ nhớ `memaudit` & Stress Test 20% – 30% – 50% Zero Leak

* **Kiểm toán trực tiếp trên console xv6 khi tải thực tế và ngắt kết nối đột ngột (`client abort`):**
  Sau hàng nghìn gói tin truyền nhận và hủy tải giữa chừng (`^C`), lệnh `memaudit` xác nhận đối chiếu khớp tuyệt đối `free(480) + rx_ring(32) = 512/512`, `pcb_free = 31/32` (`listen = 1`), `leaked = 0`, `zombie = 0`, mã SHA-256 của tệp 1 MB tải về trùng khớp 100%:

  ![Kiem toan memaudit tren xv6 va tai file 1 MB khop SHA-256](image_hiep/image.png)

* **Stress Test liên hoàn mất gói khắc nghiệt 20% / 30% / 50% (`test_week6_zero_leak.py`):**
  Hoàn thành toàn bộ 6 pha thử thách liên tiếp không khởi động lại QEMU (tải 1 MB ở 20% và 30% loss, tải `README` ở 50% loss, kill `curl` giữa chừng 3 lần ở 30% loss, 8 kết nối song song ở 20% loss), cả **7/7** biên bản kiểm toán đều đạt `PASS` (`min_free = 447/512`, `0` rò rỉ):

  ![Ket qua 6 pha stress test mat goi cuc doan va kiem toan zero-leak](<image_doang/image copy.png>)

---

### 3. Lê Anh Đức (TV3) — Stress Test 50 kết nối `ApacheBench`, Benchmark `sendfile` & Bộ 4 Demo 1-Click

* **Stress Test đa kết nối đồng thời với ApacheBench (`scripts/demo4_ab_concurrency.sh`):**
  Vượt qua cả hai kịch bản `ab -n 200 -c 8` (`1.14s`, `175.48 req/s`) và `ab -n 200 -c 50` với **200/200 requests thành công (`Failed requests: 0`)**; kiểm toán `memaudit -f -w 25` ngay sau tải nặng xác nhận thu hồi nguyên vẹn `512/512 mbuf` (`leaked = 0, zombie = 0`):

  ![Demo 4 Stress Test ApacheBench 8 va 50 ket noi dong thoi](image_duc/image.png)

* **Kiểm chứng cốt lõi 1 MB mất gói 10% (`demo1`) & Benchmark chu kỳ CPU `sys_sendfile` (`demo3`):**
  - `demo1_core_1mb_loss10.sh`: Tải 1 MB dưới mất gói 10% trong **0.83s** (`1227.7 KB/s`), mã SHA-256 trùng khớp 100%.
  - `demo3_sendfile_benchmark.sh`: So với `read() + write()` truyền thống (`4,096` syscalls, `2598.26 M cycles`), Zero-Copy `sys_sendfile` chỉ tốn `1` syscall duy nhất (`1333.51 M cycles`), **tiết kiệm 48.7% chu kỳ CPU** (vượt mục tiêu $\ge 25\%$):

  ![Demo 1 tai 1 MB loss 10% va Demo 3 benchmark chu ky CPU sendfile](<image_duc/image copy.png>)

* **So sánh Reno vs BBR 1-Click (`demo2`) & Kiểm thử tự động HTTP Stress (`test_ab_stress.py`):**
  `demo2_reno_vs_bbr.sh` ghi nhận BBR đạt `0.56s` (`1837.4 KB/s`) so với Reno `3.05s` (`335.8 KB/s` — nhanh gấp **5.45x**); toàn bộ suite kiểm thử HTTP tự động đều pass 100%:

  ![Demo 2 Reno vs BBR va bo kiem thu tu dong HTTP](<image_duc/image copy 2.png>)
