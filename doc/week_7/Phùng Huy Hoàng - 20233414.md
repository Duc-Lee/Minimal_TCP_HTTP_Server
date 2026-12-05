# TIẾN TRÌNH TUẦN 7 - PHÙNG HUY HOÀNG (MSSV: 20233414)
## Báo Cáo Triển Khai: Ring Buffer Sự Kiện `cwnd`/FSM Trong Kernel (`SYS_tcpevents`), Biểu Đồ So Sánh Đa Thuật Toán & Báo Cáo HTML Tương Tác

* **Người thực hiện:** Phùng Huy Hoàng - MSSV: 20233414
* **Tuần:** Tuần 7 (Week 7)
* **Repository:** Minimal_TCP_HTTP_Server (xv6-riscv 64-bit)

---

## 1. Mục Tiêu Kỹ Thuật Tuần 7

Theo lộ trình phối hợp Tuần 7 (`plans/weeks/week_7.md`, `plans/members/member_2_tv2.md`), nhiệm vụ trọng tâm của Thành viên 2 là xây dựng **lớp telemetry có cấu trúc ngay trong kernel** và **bộ công cụ trực quan hóa đa thuật toán thời gian thực**:

1. **Kernel TCP Event Ring Buffer & Thống kê 11 trạng thái FSM (`SYS_tcpevents = 36`):**
   - Ghi nhận mọi biến thiên `cwnd`, `ssthresh`, `rtt_us`, `min_rtt_us`, tốc độ truyền `delivery_kbps`, thuật toán (`CC_RENO` / `CC_BBR` / `CC_BASIC`), pha BBR (`STARTUP`, `DRAIN`, `PROBE_BW`, `PROBE_RTT`) và loại sự kiện (`TCP_EV_*`) kèm dấu thời gian microsecond `tick_us` vào vòng đệm tròn `256` phần tử trong kernel (`kernel/tcp_cc.c`).
   - Chuẩn hóa hàm tổng hợp tức thời phân bố **11 trạng thái TCP FSM** (`CLOSED .. TIME_WAIT`), dùng chung bộ duyệt pool `tcp_scan_pool()` với `tcp_audit()` để tránh trùng lặp logic và đảm bảo bất biến pool `32` PCB.
   - Bổ sung giao diện dòng lệnh qua `netstat -e [N]`, `netstat -e [N] -j` (xuất JSON cho Dashboard / script), và kernel selftest `netstat -E`.
2. **Nâng cấp `scripts/plot_cwnd.py` — Trực quan hóa so sánh, tô pha BBR, `--live` & HTML Tương tác:**
   - **So sánh chồng đường (`--compare`):** Vẽ đồng thời **Basic (Fixed 16 MSS) vs TCP Reno vs Google BBR** ở mức mất gói 10% trên cùng trục thời gian (kèm đồ thị phụ `Delivery Rate KB/s` bên dưới), có tự động thu gọn cửa sổ hiển thị khi `Basic` bị treo timeout kéo dài và chú thích rõ điểm tiếp diễn RTO.
   - **Tô nền 4 pha BBR (`STARTUP` / `DRAIN` / `PROBE_BW` / `PROBE_RTT`):** Hiển thị vùng màu phân tách từng pha BBR trên cả biểu đồ đơn lẫn biểu đồ so sánh, gắn nhãn sự kiện `Fast Retransmit` & `RTO Timeout`.
   - **Chế độ theo dõi trực tiếp (`--live` / `--watch`) & Báo cáo HTML tương tác (`visual_report.html`):** Hỗ trợ đọc liên tục từ log hoặc JSON API (`/api/metrics`), và xuất báo cáo HTML5 độc lập 100% offline cho phép zoom, pan, bật/tắt đường, đổi trục X (`Thời gian (s)` / `Tiến độ (%)` / `Event Index`) và rê chuột xem chi tiết từng mẫu.
3. **Kiểm thử tự động & Đảm bảo không hồi quy (`tests/tcp/test_week7_telemetry.py`):**
   - Kiểm chứng xoay vòng 256 slot không rò rỉ `mbuf`, bắt thực tế $\ge 128$ sự kiện trong phiên tải 1 MB ở 10% loss và chạy lại toàn bộ 9 suite kiểm thử trong `tests/run_tests.py`.

---

## 2. Chi Tiết Triển Khai Kỹ Thuật

### 2.1. Cấu trúc dữ liệu & Syscall `SYS_tcpevents` (`#36`)

1. **Đồng bộ cấu trúc `struct tcp_event` (40 bytes) & `struct tcp_fsm_counts` (`kernel/net.h`, `user/user.h`):**
   ```c
   struct tcp_event {
     uint64 tick_us;       // dau thoi gian microsecond (tcp_now_us)
     uint32 seq;           // so thu tu su kien don dieu (>= 1)
     uint32 cwnd;          // congestion window (bytes)
     uint32 ssthresh;      // slow start threshold (bytes)
     uint32 rtt_us;        // RTT gan nhat (us)
     uint32 delivery_kbps; // toc do chuyen phat tuc thoi (KB/s)
     uint16 local_port;
     uint16 remote_port;
     uint8  cc_algo;       // CC_RENO (0), CC_BBR (1), CC_BASIC (2)
     uint8  bbr_state;     // BBR_STARTUP..BBR_PROBE_RTT (0..3)
     uint8  event_type;    // TCP_EV_INIT..TCP_EV_BBR_PROBE_RTT
     uint8  pad;
     uint32 min_rtt_us;    // min RTT cua so 10s (us)
   };

   struct tcp_fsm_counts {
     uint32 counts[TCP_FSM_NUM_STATES]; // 11 trang thai CLOSED..TIME_WAIT
     uint32 total_active;               // tong PCB khac TCP_CLOSED
     uint32 pcb_free;                   // so PCB ranh trong free_list
     uint32 zombie;                     // PCB CLOSED, sock == 0, ngoai free_list
     uint32 total_events;               // tong su kien da ghi tu luc boot
   };
   ```

2. **An toàn khóa & Copy theo lô trong `kernel/tcp_cc.c` & `kernel/sysnet.c`:**
   - Vì `tcp_cc_init()` có thể chạy dưới `tcp_mgr.lock` còn `tcp_cc_on_ack()`/`on_timeout()` chạy dưới `pcb->lock`, khóa `tcp_ev_ring.lock` được thiết kế là **leaf lock thuần túy** (chỉ ghi `struct tcp_event` nội bộ RAM rồi nhả khóa ngay, tuyệt đối không gọi `kalloc()`, `printk()` hay `either_copyout()` khi đang giữ khóa).
   - Trong `sys_tcpevents()` (`kernel/sysnet.c`), nhân hệ điều hành chỉ mượn **1 trang `kalloc()`** làm bounce buffer (`PGSIZE / 40 = 102` phần tử/lượt) và đọc dần theo chuỗi tăng dần `seq >= cur_seq` qua `tcp_events_start_seq()` + `tcp_events_copy_batch()`. Cơ chế này truyền trọn vẹn tối đa `256` sự kiện qua `either_copyout()` mà không tràn stack kernel `4 KB` và không giữ spinlock khi copy sang user space.
   - Bổ sung vào `tcp_cc_trace()` dòng log UART tương thích ngược cho `parse_log()`:
     ```text
     cwnd: t=<ticks> <EV> cwnd=<B> ssthresh=<B> rtt_us=<us> kbps=<rate> phase=<0..3> t_us=<us>
     ```

3. **Dùng chung bộ duyệt `tcp_scan_pool()` trong `kernel/tcp.c`:**
   - Gộp logic duyệt `tcp_mgr.free_list` và mảng `tcp_mgr.pcbs[32]` vào một helper duy nhất `tcp_scan_pool(struct net_audit *a, struct tcp_fsm_counts *fsm)` phục vụ cả `tcp_audit()` (TV1) lẫn `tcp_get_fsm_counts()` (TV2), giữ đúng thứ tự khóa `tcp_mgr.lock -> pcb->lock` và chỉ đọc `tcp_events_total_count()` sau khi đã nhả `tcp_mgr.lock`.

### 2.2. Tiện ích dòng lệnh `user/netstat.c` & Selftest `netstat -E`

* `netstat -E`: Gọi `tcpevents(0, -1, 0)` kích hoạt `tcp_events_selftest()` trong kernel — tự động đẩy `300` sự kiện vượt dung lượng vòng đệm `256`, đọc lại theo lô `64` phần tử kiểm tra tính liên tục `seq`, xác nhận bất biến pool `32` PCB và đối soát `mbuf` trước/sau không đổi (`leaked=0`).
* `netstat -e [N]`: Đọc `N` sự kiện mới nhất (mặc định `128`, tối đa `256`) bằng bộ nhớ heap (`malloc`/`free` tránh vượt giới hạn stack `4 KB` của user process trong xv6) và in bảng phân bố FSM cùng bảng chuỗi `SEQ / TIME_US / CC / PHASE / EVENT / CWND / SSTH / RTT_US / KB/S` bằng helper `print_pad()` / `print_u64_pad()` do `user/printf.c` của xv6 không hỗ trợ width specifier kiểu `%-6u`.
* `netstat -e [N] -j`: Xuất chuỗi JSON gọn qua buffer gom lô `2 KB` (`struct out_buf` + `write(1, ...)` thay vì gọi `printf()` ~40.000 lần `write(1, &c, 1)` qua UART `tx_lock`), rút ngắn thời gian dump 256 sự kiện xuống dưới 1 giây phục vụ parse tự động và Web Dashboard.

### 2.3. Nâng cấp trình trực quan hóa `scripts/plot_cwnd.py`

* **Hỗ trợ đầu vào kép (UART Log & JSON):** Hàm `load` tự nhận diện cả file trace `cwnd:` truyền thống lẫn dữ liệu JSON từ `netstat -e -j` / `/api/metrics`. Sử dụng **giá trị trung vị (median)** của `delivery_kbps` thay cho trung bình cộng đơn giản để tránh gai tốc độ ở gói ACK đầu tiên làm sai lệch chỉ số khi `Basic` bị stall dài hạn.
* **Tô dải màu pha BBR & Gắn nhãn sự kiện thông minh:** `STARTUP` (xanh lá nhạt), `DRAIN` (vàng cam nhạt), `PROBE_BW` (xanh dương nhạt), `PROBE_RTT` (tím nhạt), kèm chống đè nhãn `FR`/`RTO`.
* **Đồ thị chồng đa thuật toán (`--compare`):** Vẽ 2 khung đồng bộ: khung trên là đường `cwnd` chồng của Basic / Reno / BBR trên dải pha BBR; khung dưới là tốc độ chuyển phát `Delivery Rate (KB/s)`. Nếu thuật toán nền (`Basic`) bị treo quá $2.2\times$ thời gian hoàn tất của `Reno`/`BBR`, trục X tự căn theo ngưỡng hoàn tất kèm chú thích mũi tên ở mép phải để không ép dẹt đường cong `BBR` và `Reno`.
* **Báo cáo HTML tương tác (`--html`) & Chế độ `--live`:** Nhúng JSON chuỗi sự kiện trực tiếp vào HTML5 Canvas (zoom bằng cuộn chuột, kéo pan, hover tooltip chi tiết từng millisecond, lọc bảng sự kiện, chuyển đổi trục X `Thời gian (s)` / `Tiến độ (%)` / `Event Index`) và chế độ `--live --interval` cập nhật file PNG/HTML nguyên tử (`os.replace`) hoặc vẽ ANSI TrueColor ngay trên terminal (`--terminal`).

---

## 3. Kết Quả Thực Nghiệm & Trực Quan Hóa Tuần 7

### 3.1. Xác minh CLI Kernel Ring Buffer (`netstat -E` & `netstat -e`)

Kết quả chạy trực tiếp trên QEMU sau khi tải `largefile.bin`:
```text
$ netstat -E
tcp_events_selftest: PASS (ring=256 wrapped 300->256, fsm_active=0, leaked=0)
netstat -E: PASS

$ netstat -e 12
=== TCP FSM DISTRIBUTION (active=1, free=31, zombie=0, total_events=442) ===
  CLOSED       : 31
  LISTEN       : 1
  ESTABLISHED  : 0
  TIME_WAIT    : 0

=== KERNEL CWND EVENT RING BUFFER (showing 12/256) ===
SEQ   TIME_US     CC    PHASE      EVENT          CWND    SSTH    RTT_US  KB/S    
431   5766845     BBR   PROBE_BW   BBR_PROBE_BW   37100   65535   254     5382    
432   5771958     BBR   PROBE_BW   BBR_PROBE_BW   35700   65535   191     7158    
433   5778370     BBR   PROBE_BW   BBR_PROBE_BW   34300   65535   279     4900    
...
```

### 3.2. Trực quan hóa So sánh Đa thuật toán ở 10% Loss (`test_week7_telemetry.py --full`)

Trong lượt chạy xuất hồ sơ đầy đủ vào `doc/week_7/` (`Basic timeout=20s`, `Reno`, `BBR` tải `largefile.bin` 1 MB tại `setloss 10`):
* **TCP Cơ bản (`setcc 2`):** Bị stall hoàn toàn qua giới hạn `20.02s` (chỉ nhận được `127,400 B`), cửa sổ kẹt phẳng tại `22,400 B` (`16 MSS`) với median `delivery_kbps = 27 KB/s`.
* **TCP Reno (`setcc 0`):** Hoàn tất 1 MB trong **`4.62s`** (`221.5 KB/s` goodput), đường `cwnd` bị kẹp thấp theo chu kỳ cưa răng cưa kèm **45** lần `Fast Retransmit` và **13** lần `RTO Timeout`.
* **Google BBR (`setcc 1`):** Hoàn tất 1 MB trong **`2.52s`** (`407.1 KB/s` goodput — nhanh gấp **1.83x** so với Reno), chuyển pha rõ nét `STARTUP` $\rightarrow$ `DRAIN` $\rightarrow$ `PROBE_BW` với **54** lần `Fast Retransmit` và **0 lần RTO Timeout**, duy trì `cwnd` cao quanh `30,800 – 40,600 B` (`22–29 MSS`).
* Kiểm toán ring buffer qua `netstat -e 256 -j` ghi nhận **`256/256`** sự kiện (`total_recorded = 753`), `fsm = [31, 1, 0, ...]`, `zombie = 0`, `leaked = 0`.

![So sanh da thuat toan Basic vs Reno vs Google BBR tai loss 10%](cwnd_compare_loss10.png)

![Bien thien cwnd Google BBR to nen 4 pha tai loss 10%](cwnd_bbr_phases_loss10.png)

![Bien thien cwnd TCP Reno voi su kien Fast Retransmit va RTO tai loss 10%](cwnd_reno_loss10.png)

> **Báo cáo HTML tương tác & JSON mẫu:** Xem trực tiếp trên trình duyệt tại [`visual_report.html`](visual_report.html) và snapshot JSON [`tcpevents_snapshot.json`](tcpevents_snapshot.json).

### 3.3. Kiểm thử hồi quy toàn hệ thống sau chỉnh sửa cuối (`make clean && make -j4 && make fs.img && python3 tests/run_tests.py`)

Biên dịch sạch không cảnh báo (`-Wall -Werror`) và chạy toàn bộ **9/9 suite kiểm thử đều PASS 100%**:

| Bộ kiểm thử | Kết quả quan sát thực tế | Trạng thái |
| :--- | :--- | :---: |
| `tests/tcp/test_state.py` | 6/6 bài test (3-way handshake, RST, half-close, fragmented, 1MB, abort) | **PASS** |
| `tests/tcp/test_edge_cases.py` | 5/5 bài test (`netstat -t` PASS, `rst=3.8ms`, abort `leaked=0/zombie=0`, 40 conn burst `tw=0` sau 2MSL) | **PASS** |
| `tests/http/test_http11.py` | 5/5 bài test HTTP/1.1 Keep-Alive, MIME, Worker Pool | **PASS** |
| `tests/http/test_sendfile.py` | 3/3 bài test (`2.28s` gửi 1 MB, Keep-Alive) | **PASS** |
| `tests/http/test_ab_stress.py` | `ab -c 50` 200/200 (`30.05s`), `leaked=0/zombie=0`, `sendfile` giảm **55.1%** CPU cycles (`9286.0M -> 4168.4M`) | **PASS** |
| `tests/tcp/test_bbr.py` | Loss 10%: Reno TB `4.00s` (`255.8 KB/s`) vs BBR TB `1.98s` (`518.4 KB/s`) $\rightarrow$ **2.03x** | **PASS** |
| `tests/tcp/test_hwclock.py` | Đơn điệu `0` lần lùi, RTT/delivery rate hợp lệ, tải 1 MB (`1.38s`) | **PASS** |
| `tests/tcp/test_stress.py` | `15/15` trong `4.5s`, `free=480/512`, `min_free=470/512` | **PASS** |
| `tests/tcp/test_week7_telemetry.py` | `netstat -E` ok, Reno `4.32s`, BBR `1.35s` (`758.7 KB/s`), `ring_events=256/699`, BBR `['DRAIN','PROBE_BW','STARTUP']`, `leaked=0`, kiểm tra PNG/HTML/`--live` | **PASS** |

---

## 4. Hướng Dẫn Chạy & Quan Sát Kết Quả Tuần 7

1. **Biên dịch & kiểm thử toàn hệ thống (gồm cả bộ telemetry Tuần 7):**
   ```bash
   make -j4 && make fs.img
   python3 tests/run_tests.py
   ```
2. **Chạy đầy đủ benchmark so sánh 3 thuật toán ở loss 10% & sinh toàn bộ biểu đồ + HTML tương tác vào `doc/week_7/`:**
   ```bash
   python3 tests/tcp/test_week7_telemetry.py --full --no-open
   ```
   *(Bỏ `--no-open` hoặc dùng `--terminal` nếu muốn tự bật cửa sổ xem ảnh / in ANSI TrueColor ra terminal. Mở trực tiếp `doc/week_7/visual_report.html` bằng Chrome/Firefox để zoom/pan và rê chuột xem chi tiết.)*
3. **Vẽ đồ thị thủ công hoặc chạy chế độ theo dõi Live:**
   ```bash
   python3 scripts/plot_cwnd.py --live --interval 0.5 -i /tmp/week7_telemetry.log -o /tmp/live_cwnd.png --terminal
   ```
4. **Kiểm tra thủ công trong console xv6 (`make qemu`):**
   ```text
   netstat -E
   httpd &
   setloss 10
   ```
   Sau khi tải tệp qua `curl`, chạy `netstat -e 32` hoặc `netstat -e 128 -j` để xem ngay phân bố 11 trạng thái FSM và chuỗi sự kiện trong vòng đệm kernel.

---

## 5. Danh Mục Tệp Thay Đổi Trong Tuần 7

| Tệp tin | Loại thay đổi | Chi tiết kỹ thuật |
| :--- | :--- | :--- |
| `kernel/syscall.h`, `kernel/syscall.c`, `user/usys.pl` | Chỉnh sửa | Thêm syscall `SYS_tcpevents` số hiệu `36` |
| `kernel/net.h`, `user/user.h` | Chỉnh sửa | Định nghĩa `TCP_EV_*`, `TCP_EVENT_RING_SIZE (256)`, `struct tcp_event` (`40 B`), `struct tcp_fsm_counts` (`11` trạng thái) và prototype `tcpevents()` |
| `kernel/tcp_cc.c` | Chỉnh sửa | Cài đặt `tcp_ev_ring` với leaf lock, `tcp_cc_trace()` ghi log + đẩy ring buffer kèm `tick_us`/`rtt_us`/`delivery_kbps`/`bbr_state`, hàm đọc lô `seq` và selftest `tcp_events_selftest()` |
| `kernel/tcp.c` | Chỉnh sửa | Khởi tạo ring từ `tcp_init()`, tách helper dùng chung `tcp_scan_pool()` cho `tcp_audit()` và `tcp_get_fsm_counts()` |
| `kernel/sysnet.c` | Chỉnh sửa | Cài đặt `sys_tcpevents()` copy từng lô qua bounce page `kalloc()` |
| `user/netstat.c` | Chỉnh sửa | Bổ sung `netstat -E` (selftest), `netstat -e [N]` (bảng FSM + event ring), `netstat -e [N] -j` (xuất JSON) |
| `scripts/plot_cwnd.py` | Nâng cấp | Hỗ trợ parser kép log/JSON, median rate, dải màu 4 pha BBR, `--compare` vẽ chồng đa thuật toán + `Delivery Rate`, `--html` báo cáo HTML5 tương tác, `--live` theo dõi thời gian thực |
| `tests/tcp/test_week7_telemetry.py`, `tests/run_tests.py` | Tạo mới & Tích hợp | Bộ test tự động kiểm tra ring buffer, FSM, zero-leak, `--live`, PNG/HTML và đưa vào `ALL_TESTS` |
| `doc/week_7/` | Tạo mới | Báo cáo TV2, ảnh `cwnd_compare_loss10.png`, `cwnd_bbr_phases_loss10.png`, `cwnd_reno_loss10.png`, `tcpevents_snapshot.json` và `visual_report.html` |
