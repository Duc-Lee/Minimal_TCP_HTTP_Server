# KẾ HOẠCH TUẦN 7: TRỰC QUAN HÓA TOÀN DIỆN & GIÁM SÁT THỜI GIAN THỰC

> **Mục tiêu Tuần 7:** Biến toàn bộ ngăn xếp TCP/IP, bộ điều khiển tắc nghẽn (Reno/BBR), bộ nhớ `mbuf` và Web Server `xv6-riscv` từ trạng thái chạy ngầm/log chữ khô khan thành **hệ thống trực quan thời gian thực (Live Observability & Interactive Visualization)** phục vụ demo hội đồng, so sánh khoa học và gỡ lỗi trực tiếp ngay trên trình duyệt lẫn terminal.

---

## 1. Tổng Quan Kiến Trúc Trực Quan Hóa (End-to-End Pipeline)

Ở Tuần 1–6, hệ thống đã hoàn thiện lõi kỹ thuật (zero-leak `mbuf`, Reno RFC 5681, Google BBR, `sendfile` zero-copy, 4 kịch bản benchmark). Sang **Tuần 7**, cả 3 thành viên cùng mở một trục dữ liệu khép kín từ **Kernel -> Syscall -> HTTP/Console UI -> Host Visualizer**:

```mermaid
flowchart LR
    subgraph K["Kernel Space (xv6-riscv)"]
        TV1K["TV1: mbuf / E1000 / ARP / tcp_timer"]
        TV2K["TV2: tcp_cc / tcp FSM / Event Ring Buffer"]
    end

    subgraph S["Syscall Bridge"]
        SYS1["memaudit (#34) & get_loss_rate (#29)"]
        SYS2["netstat (#30) & tcpevents (#36)"]
        SYS3["cpucycles (#35) & get_cc (#32)"]
    end

    subgraph U["User Space Visualization (TV3 + TV1)"]
        HTTPD["httpd: Endpoint GET /api/metrics"]
        TUI1["memaudit ANSI Watermark (-w)"]
        TUI2["tcptrace Color Dashboard & Sparkline"]
    end

    subgraph H["Host Display & Interactive Plots (TV2 + TV3)"]
        WEB["Browser Live Web Dashboard (user/index.html)"]
        PLOT["plot_cwnd.py: Live Dual-Curve & HTML Report"]
    end

    TV1K --> SYS1
    TV2K --> SYS2
    SYS1 --> TUI1
    SYS1 --> HTTPD
    SYS2 --> TUI2
    SYS2 --> HTTPD
    SYS3 --> HTTPD
    HTTPD -->|"Polling JSON 300ms"| WEB
    TV2K -->|"UART / JSON Telemetry"| PLOT
```

---

## 2. Giao Diện Đích Cần Đạt (Target UI Mockup)

### 2.1. Live Web Monitoring Dashboard (`user/index.html` trên Chrome / Firefox)
Trang mặc định `http://127.0.0.1:20080/` không còn là trang HTML tĩnh đơn điệu mà trở thành **Bảng điều khiển trực quan 4 khung** (CSS/JS + inline SVG thuần, không phụ thuộc Internet/CDN, nạp trực tiếp từ `fs.img`):

```text
+---------------------------------------------------------------------------------------------------+
|  xv6-riscv TCP/IP & HTTP/1.1 LIVE MONITOR     [CC: BBR]   [Loss Sim: 10%]   [Workers: 8]   [LIVE] |
+-------------------------------------------------+-------------------------------------------------+
| 1. CONGESTION WINDOW (cwnd) & BBR PHASES (LIVE) | 2. ZERO-LEAK MBUF POOL (512 BUFFERS AUDIT)      |
|   32 |        /\    /\   [PROBE_BW]             |   Free   [████████████████████████░░░] 452/512  |
|   24 |   /\  /  \  /  \_____   /\               |   RX Ring[██░░░░░░░░░░░░░░░░░░░░░░░░░]  32/512  |
|   16 |  /  \/    \/         \_/  \              |   TX/RTX [█░░░░░░░░░░░░░░░░░░░░░░░░░░]  24/512  |
|    8 | / [STARTUP] [DRAIN]    [PROBE_RTT]       |   OOO/ARP[░░░░░░░░░░░░░░░░░░░░░░░░░░░]   4/512  |
|    0 +------------------------------------> t   |   Accounted: 512/512 | Min Free: 421 | LEAK: 0  |
+-------------------------------------------------+-------------------------------------------------+
| 3. THROUGHPUT, RTT & E1000 PACKET LOSS          | 4. TCP FSM CONNECTIONS & ZERO-COPY BENCHMARK    |
|   Delivery Rate : 514.1 KB/s (Peak: 786 KB/s)   |   LISTEN: 1 | ESTAB: 2 | TW: 0 | ZOMBIE: 0     |
|   Smoothed RTT  : 14.2 ms   (MinRTT: 8.0 ms)    |   sendfile()    : 215k cycles [████░░░░]        |
|   TX Packets    : 12,480    (Drop Sim: 1,241)   |   read/write()  : 680k cycles [█████████████]   |
|   Fast Retrans  : 18        (Timeout: 2)        |   [Tai 1MB (BBR)]  [Tai README]  [Reset Trace]  |
+-------------------------------------------------+-------------------------------------------------+
```

### 2.2. Console Terminal Trực Quan Trong xv6 (`tcptrace` + `memaudit`)
Trên cửa sổ QEMU serial hoặc SSH/tmux khi chạy demo:
* **Phân màu theo trạng thái:** Xanh lá (`STARTUP` / `ESTABLISHED` / `LEAK=0`), Vàng (`DRAIN` / `PROBE_RTT` / `TIME_WAIT`), Đỏ (`FAST_RETX` / `TIMEOUT` / cảnh báo `min_free` thấp).
* **Lịch sử biến thiên ngay trên terminal:** `tcptrace` hiển thị sparkline `▁▂▃▄▅▆▇█` cho chuỗi 20 mẫu `cwnd` gần nhất cùng pha BBR và bộ đếm `rtx`/`ooo`.

---

## 3. Phân Công Chi Tiết Cho Cả 3 Thành Viên

| Thành viên | Vai trò Tuần 7 | Module phụ trách | Sản phẩm bàn giao (Deliverables) |
| :--- | :--- | :--- | :--- |
| **TV1**<br>Nguyễn Vũ Hiệp | **Hạ tầng Telemetry L2/L3 & `mbuf` Watchdog** | `kernel/mbuf.c`, `kernel/e1000.c`, `kernel/arp.c`, `kernel/tcp_timer.c`, `user/memaudit.c` | Bổ sung bộ đếm sự kiện TX/RX/Drop/ARP/RTO theo chu kỳ, nâng cấp `memaudit -w` hiển thị thanh watermark màu & chế độ xuất compact JSON/CSV phục vụ UI. |
| **TV2**<br>Phùng Huy Hoàng | **Kernel Event Ring Buffer & Live Comparison Plots** | `kernel/tcp_cc.c`, `kernel/tcp.c`, `kernel/sysnet.c`, `kernel/syscall.h`, `scripts/plot_cwnd.py` | Ring buffer sự kiện TCP (`SYS_tcpevents #36`) ghi `cwnd`, `ssthresh`, `rtt_us`, `bbr_state`, `event_type`, FSM 11 trạng thái; nâng cấp `plot_cwnd.py` vẽ đè Reno vs BBR vs Basic + tô vùng pha BBR + xuất HTML tương tác & chế độ `--live`. |
| **TV3**<br>Lê Anh Đức | **Live Web Dashboard, JSON API & Visual Demo Scripts** | `user/httpd.c`, `user/index.html`, `user/tcptrace.c`, `scripts/demo1..4.sh` | Endpoint `GET /api/metrics` trên `httpd`, giao diện `index.html` 4 panel tự cập nhật SVG/Canvas, `tcptrace` màu + sparkline, kịch bản `demo*.sh` tự bật Dashboard & biểu đồ trực tiếp. |

### 3.1. Nhiệm Vụ Cụ Thể Theo Từng Thành Viên

#### Thành viên 1 (TV1 — Hạ tầng Mạng & Bộ nhớ Telemetry)
1. **Mở rộng số liệu thời gian thực L2/L3 & Bộ đệm (`kernel/mbuf.c`, `kernel/e1000.c`, `kernel/arp.c`, `kernel/tcp_timer.c`):**
   * Bổ sung thống kê tốc độ tức thời (delta giữa 2 lần đọc): `rx_bytes`, `tx_bytes`, số lần kích hoạt `rto_backoff`, số sự kiện `arp_miss` / `arp_resolve` vào cấu trúc audit mạng (`struct net_audit`).
   * Đảm bảo các hàm đọc bộ đếm chạy O(1) với spinlock nhẹ, không làm nghẽn interrupt E1000 khi Web Dashboard polling 3–4 lần/giây.
2. **Nâng cấp `user/memaudit.c` thành bảng giám sát trực quan (`memaudit -w`):**
   * Vẽ thanh tỷ lệ 512 `mbuf` (Free / RX Ring / TX Inflight / Retransmit Queue / Out-of-Order / ARP Pending) kèm ngưỡng màu cảnh báo (Xanh khi `free > 50%`, Vàng khi `20%–50%`, Đỏ khi `< 20%`).
   * Bổ sung cờ xuất dữ liệu gọn (ví dụ `memaudit -j` hoặc hàm helper user-space) để kiểm tra bảo toàn bộ nhớ trực tiếp ngay trong lúc stress test.
3. **Kịch bản trình diễn trực quan mất gói động:**
   * Phối hợp kiểm thử chuyển đổi `setloss 0 -> 10 -> 20 -> 0` khi trình duyệt đang mở Live Dashboard, chứng minh đường Drop Packet tăng ngay lập tức và quay về 0 leak sau khi hoàn tất.

#### Thành viên 2 (TV2 — Kernel Event Ring Buffer & Biểu Đồ So Sánh Live)
1. **Thiết kế Kernel TCP Event Ring Buffer (`SYS_tcpevents = 36` trong `kernel/syscall.h`, `kernel/sysnet.c`, `kernel/tcp_cc.c`, `kernel/tcp.c`):**
   * Thay vì chỉ `printf` rời rạc ra UART làm chậm/trộn log khi chạy đa luồng, thêm ring buffer vòng tròn kích thước cố định (ví dụ `128` hoặc `256` entries) trong kernel lưu các mốc biến thiên `cwnd`:
     - `tick_us` (mốc thời gian microsecond)
     - `conn_id` / `lport` / `rport`
     - `cc_mode` (0=Reno, 1=BBR, 2=Basic) & `bbr_state` (`STARTUP`, `DRAIN`, `PROBE_BW`, `PROBE_RTT`)
     - `cwnd`, `ssthresh`, `rtt_us`, `delivery_kbps`
     - `event_flags` (`SLOW_START`, `CA`, `FAST_RETX`, `TIMEOUT`, `BBR_PHASE_CHANGE`)
   * Bổ sung bộ đếm phân bố **11 trạng thái TCP FSM** (`CLOSED`, `LISTEN`, `SYN_SENT`, `SYN_RECV`, `ESTABLISHED`, `FIN_WAIT_1`, `FIN_WAIT_2`, `CLOSE_WAIT`, `CLOSING`, `LAST_ACK`, `TIME_WAIT`) để trả về cho Web UI vẽ biểu đồ cột/thẻ trạng thái.
2. **Nâng cấp `scripts/plot_cwnd.py` & Trình xuất Báo cáo Tương tác HTML:**
   * **Đồ thị chồng đa thuật toán (Overlay Comparison):** Tự động căn trục thời gian (hoặc tiến độ truyền 0%–100% file 1 MB) để vẽ chung **3 đường: Basic vs TCP Reno (cưa răng cưa) vs Google BBR (ổn định cao)** kèm băng thông trung bình trên cùng một khung hình.
   * **Tô màu pha Google BBR (Phase Shading):** Tô nền 4 vùng màu nhạt cho `STARTUP`, `DRAIN`, `PROBE_BW`, `PROBE_RTT` và gắn mũi tên chú thích tại các điểm `Fast Retransmit` / `RTO Timeout` của Reno.
   * **Chế độ Live (`--live` / `--watch`) & Báo cáo HTML tương tác (`doc/week_7/visual_report.html`):** Hỗ trợ cập nhật đồ thị trong khi benchmark đang chạy và xuất 1 file HTML tự chứa SVG/Canvas cho phép di chuột xem giá trị `cwnd`/`RTT` tại từng millisecond.

#### Thành viên 3 (TV3 — Web Monitoring Dashboard, `/api/metrics` & Console TUI)
1. **Bổ sung Endpoint Telemetry trên Web Server (`user/httpd.c`):**
   * Xử lý tuyến `GET /api/metrics`: gọi `memaudit()`, `netstat()`, `tcpevents()`, `get_loss_rate()`, `get_cc()`, `cpucycles()` để trả về chuỗi JSON nhẹ (`Content-Type: application/json`, `Cache-Control: no-store`, hỗ trợ HTTP/1.1 Keep-Alive để trình duyệt polling mượt mà không tạo rác `TIME_WAIT`).
   * Tùy chọn tuyến `GET /api/events` (trả chuỗi mẫu ring buffer mới nhất) và thống kê chu kỳ CPU tích lũy của `sendfile` vs `read/write`.
2. **Xây dựng Live Web Monitoring Dashboard (`user/index.html`):**
   * Thiết kế giao diện tối giản, hiện đại dùng **100% HTML + CSS + JavaScript + SVG/Canvas nội tuyến** (tổng dung lượng gọn để nhúng vừa `fs.img` qua `mkfs`, không gọi thư viện CDN bên ngoài).
   * Tự động polling `/api/metrics` mỗi 300–500ms để cập nhật mượt 4 khối trực quan: Biểu đồ `cwnd`/`ssthresh` thời gian thực, Thanh kiểm toán 512 `mbuf`, Thẻ thông lượng / RTT / Drop SIM, Bảng TCP FSM & Nút bấm chạy thử `largefile.bin` kèm so sánh CPU `sendfile`.
3. **Nâng cấp Console TUI (`user/tcptrace.c`) & Bộ 4 Script Demo (`scripts/demo1..4.sh`):**
   * Bổ sung mã màu ANSI + ký tự khối `▁▂▃▄▅▆▇█` vào `tcptrace` để vẽ đường `cwnd` trượt theo thời gian ngay trong terminal xv6.
   * Cập nhật `scripts/demo2_reno_vs_bbr.sh` và `demo3_sendfile_benchmark.sh` tự động khởi chạy Live Dashboard / mở file biểu đồ so sánh trực quan sau mỗi pha chạy thay vì chỉ in bảng số liệu thuần chữ.

---

## 4. Hợp Đồng Dữ Liệu Tích Hợp (`GET /api/metrics` JSON Schema)

Để TV1, TV2 và TV3 ghép nối độc lập không xung đột, cả nhóm thống nhất định dạng JSON tối giản từ `user/httpd.c`:

```json
{
  "ts_ms": 12450,
  "cc_mode": 1,
  "cc_name": "BBR",
  "loss_rate": 10,
  "mem": {
    "total": 512, "free": 460, "min_free": 421,
    "rx": 32, "tx": 12, "rtx": 6, "ooo": 2, "arp": 0, "leaked": 0
  },
  "nic": {
    "tx_pkts": 9820, "tx_drop_sim": 981, "rx_pkts": 4120, "rx_nombuf": 0
  },
  "fsm": {
    "listen": 1, "syn_recv": 0, "estab": 2, "fin_wait": 0, "time_wait": 1, "zombie": 0
  },
  "perf": {
    "sendfile_cycles": 215000, "readwrite_cycles": 680000
  },
  "samples": [
    {"t": 12100, "cwnd": 18, "ssthresh": 32, "rtt_us": 14200, "kbps": 514, "phase": "PROBE_BW", "ev": 0},
    {"t": 12450, "cwnd": 20, "ssthresh": 32, "rtt_us": 13900, "kbps": 528, "phase": "PROBE_BW", "ev": 0}
  ]
}
```

---

## 5. Kịch Bản Trình Diễn Trực Quan Tuần 7 (Flow Trình Chiếu Hội Đồng)

```mermaid
sequenceDiagram
    participant Presenter as Nhóm DEMO (Browser & Terminal)
    participant DemoScript as Host Script (demo_visual.sh)
    participant Httpd as xv6 httpd (:20080)
    participant Kernel as xv6 Kernel (TV1 + TV2)

    Presenter->>Httpd: Mở http://127.0.0.1:20080/ (Live Dashboard)
    loop Mỗi 350ms
        Presenter->>Httpd: GET /api/metrics
        Httpd->>Kernel: memaudit() + netstat() + tcpevents()
        Kernel-->>Httpd: Trạng thái mbuf, FSM, cwnd, BBR phase
        Httpd-->>Presenter: JSON telemetry -> Vẽ lại 4 panel SVG/Canvas
    end

    Presenter->>DemoScript: Kích hoạt mất gói 10% (setloss 10) + Tải 1MB (Reno)
    DemoScript->>Httpd: curl http://127.0.0.1:20080/largefile.bin
    Note over Presenter,Kernel: Trên màn hình thấy cwnd Reno nhảy răng cưa, ssthresh tụt khi Drop Sim tăng
    
    Presenter->>DemoScript: Chuyển thuật toán BBR (setcc 1) + Tải 1MB (BBR)
    DemoScript->>Httpd: curl http://127.0.0.1:20080/largefile.bin
    Note over Presenter,Kernel: Dashboard đổi badge BBR, vùng đồ thị đi qua STARTUP -> DRAIN -> PROBE_BW mượt mà

    Presenter->>DemoScript: Kết thúc phiên tải & đối chiếu plot_cwnd.py
    Note over Presenter,Kernel: Panel mbuf báo xanh 512/512 accounted, leaked=0, xuất PNG + HTML so sánh Reno vs BBR
```

---

## 6. Tiêu Chí Nghiệm Thu Tuần 7 (Definition of Done)

1. **Dashboard Web chạy thực trên QEMU (`user/index.html` + `/api/metrics`):** Mở trình duyệt Chrome/Firefox vào `http://127.0.0.1:20080/` thấy đồ thị `cwnd`, pha BBR, thanh 512 `mbuf`, tốc độ truyền và đếm trạng thái TCP cập nhật mượt ở chu kỳ <= 500ms **không bị rò rỉ PCB/TIME_WAIT** do polling.
2. **Đồ thị so sánh khoa học rõ nét (`scripts/plot_cwnd.py`):** Một khung hình duy nhất chồng 2–3 đường (Basic / Reno / BBR ở loss 10%), chú thích sự kiện mất gói & pha BBR, xuất được cả ảnh `.png` chất lượng cao và báo cáo `.html` tương tác.
3. **Console Terminal sinh động (`tcptrace` + `memaudit -w`):** Hiển thị màu ANSI rõ ràng, không vỡ khung terminal, đồng bộ số liệu `accounted = 512/512`, `leaked = 0` với Web Dashboard.
4. **Không làm hồi quy các bài test Tuần 1–6:** Toàn bộ `python3 tests/run_tests.py`, `tests/test_week6_zero_leak.py`, `tests/tcp/test_week6_benchmark.py` vẫn **PASS 100%** sau khi tích hợp telemetry Tuần 7.
