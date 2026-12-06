// web server ho tro http/1.1, pre-fork worker pool, keep-alive, zero-copy sendfile va telemetry api

#include "kernel/types.h"
#include "kernel/stat.h"
#include "kernel/fcntl.h"
#include "user/user.h"

#define HTTP_PORT         80
#define NWORKERS          8
#define BACKLOG           64
#define REQ_BUF_SIZE      2048
#define FILE_BUF_SIZE     512
#define MAX_REQ_PER_CONN  512
#define METRICS_SAMPLES   48
#define API_BUF_SIZE      36864

// bo dem tinh trong BSS de tranh tran user stack 4KB cua xv6
static char req_buf[REQ_BUF_SIZE];
static char file_buf[FILE_BUF_SIZE];
static char api_buf[API_BUF_SIZE];
static struct tcp_event ev_buf[TCP_EVENT_RING_SIZE];
static struct tcp_stat st_buf[32];

static int force_rw = 0;
static int bench_log = 0;

// luu so chu ky cpu do duoc gan nhat cua sendfile va read/write
static uint64 last_sf_cycles = 0;
static uint64 last_rw_cycles = 0;
static int last_sf_syscalls = 0;
static int last_rw_syscalls = 0;

// tim chuoi con khong phan biet hoa thuong
static const char *
find_substr_ci(const char *haystack, const char *needle)
{
  int nlen = strlen(needle);
  for (int i = 0; haystack[i]; i++) {
    int match = 1;
    for (int j = 0; j < nlen; j++) {
      char c1 = haystack[i + j];
      char c2 = needle[j];
      if (c1 >= 'A' && c1 <= 'Z')
        c1 += 32;
      if (c2 >= 'A' && c2 <= 'Z')
        c2 += 32;
      if (c1 != c2) {
        match = 0;
        break;
      }
    }
    if (match)
      return haystack + i;
  }
  return 0;
}

// ham ho tro ghep chuoi an toan vao buffer
static int
str_append(char *dst, int dst_size, int cur_len, const char *src)
{
  while (*src && cur_len < dst_size - 1) {
    dst[cur_len++] = *src++;
  }
  dst[cur_len] = '\0';
  return cur_len;
}

// ghep so nguyen khong dau 64-bit vao chuoi
static int
u64_append(char *dst, int dst_size, int cur_len, uint64 n)
{
  char tmp[24];
  int i = 0;
  if (n == 0) {
    return str_append(dst, dst_size, cur_len, "0");
  }
  while (n > 0) {
    tmp[i++] = (char)((n % 10) + '0');
    n /= 10;
  }
  while (i > 0 && cur_len < dst_size - 1) {
    dst[cur_len++] = tmp[--i];
  }
  dst[cur_len] = '\0';
  return cur_len;
}

// ghep so nguyen co dau vao chuoi
static int
i64_append(char *dst, int dst_size, int cur_len, long n)
{
  if (n < 0) {
    cur_len = str_append(dst, dst_size, cur_len, "-");
    return u64_append(dst, dst_size, cur_len, (uint64)(-(uint64)n));
  }
  return u64_append(dst, dst_size, cur_len, (uint64)n);
}

// ghi du len bytes ra socket
static int
write_all(int fd, const char *buf, int len)
{
  int sent = 0;
  while (sent < len) {
    int w = write(fd, buf + sent, len - sent);
    if (w <= 0)
      return -1;
    sent += w;
  }
  return sent;
}

// kiem tra tham so key=val trong query string
static int
query_has_flag(const char *query, const char *flag)
{
  if (!query || !query[0])
    return 0;
  return find_substr_ci(query, flag) != 0;
}

static int
query_get_int(const char *query, const char *key, int def_val)
{
  const char *p = find_substr_ci(query, key);
  if (!p)
    return def_val;
  p += strlen(key);
  int v = atoi(p);
  return (v > 0) ? v : def_val;
}

static const char *
cc_algo_name(int algo)
{
  if (algo == CC_BBR)
    return "BBR";
  if (algo == CC_BASIC)
    return "BASIC";
  return "RENO";
}

static const char *
bbr_phase_name(int algo, int ph)
{
  static const char *names[] = { "STARTUP", "DRAIN", "PROBE_BW", "PROBE_RTT" };
  if (algo != CC_BBR)
    return "NONE";
  if (ph >= 0 && ph < 4)
    return names[ph];
  return "NONE";
}

static const char *
tcp_ev_name(uint8 code)
{
  static const char *names[] = {
    "INIT", "SLOW_START", "CONG_AVOID", "FAST_RETX",
    "PARTIAL_ACK", "RECOVERY_EXIT", "TIMEOUT", "BBR_STARTUP",
    "BBR_DRAIN", "BBR_PROBE_BW", "BBR_PROBE_RTT"
  };
  if (code < (uint8)(sizeof(names) / sizeof(names[0])))
    return names[code];
  return "UNKNOWN";
}

// xac dinh content-type theo phan mo rong cua file
static const char *
get_mime_type(const char *path)
{
  int len = strlen(path);
  if (len >= 5 && strcmp(path + len - 5, ".html") == 0)
    return "text/html; charset=utf-8";
  if (len >= 4 && strcmp(path + len - 4, ".htm") == 0)
    return "text/html; charset=utf-8";
  if (len >= 4 && strcmp(path + len - 4, ".css") == 0)
    return "text/css";
  if (len >= 3 && strcmp(path + len - 3, ".js") == 0)
    return "application/javascript";
  if (len >= 4 && strcmp(path + len - 4, ".png") == 0)
    return "image/png";
  if (len >= 4 && strcmp(path + len - 4, ".jpg") == 0)
    return "image/jpeg";
  if (len >= 5 && strcmp(path + len - 5, ".jpeg") == 0)
    return "image/jpeg";
  if (len >= 4 && strcmp(path + len - 4, ".ico") == 0)
    return "image/x-icon";
  if (len >= 4 && strcmp(path + len - 4, ".txt") == 0)
    return "text/plain; charset=utf-8";
  if (strcmp(path, "README") == 0)
    return "text/plain; charset=utf-8";
  return "application/octet-stream";
}

// gui phan hoi JSON qua HTTP/1.1 keep-alive voi Cache-Control: no-store
static void
send_json_response(int client_fd, int is_http11, int keep_alive, int is_head, const char *json, int jlen)
{
  char hdr[256];
  int hlen = 0;

  hlen = str_append(hdr, sizeof(hdr), hlen, is_http11 ? "HTTP/1.1 200 OK\r\n" : "HTTP/1.0 200 OK\r\n");
  hlen = str_append(hdr, sizeof(hdr), hlen, "Content-Type: application/json\r\nCache-Control: no-store\r\nContent-Length: ");
  hlen = u64_append(hdr, sizeof(hdr), hlen, (uint64)jlen);
  if (is_http11) {
    hlen = str_append(hdr, sizeof(hdr), hlen, "\r\nConnection: ");
    hlen = str_append(hdr, sizeof(hdr), hlen, keep_alive ? "keep-alive" : "close");
  }
  hlen = str_append(hdr, sizeof(hdr), hlen, "\r\n\r\n");

  if (write_all(client_fd, hdr, hlen) < 0)
    return;
  if (!is_head && jlen > 0)
    write_all(client_fd, json, jlen);
}

// dung JSON cho GET /api/metrics va GET /api/events
static void
handle_api_metrics(int client_fd, int is_http11, int keep_alive, int is_head, const char *query, int full_events)
{
  struct net_audit au;
  struct tcp_fsm_counts fsm;
  memset(&au, 0, sizeof(au));
  memset(&fsm, 0, sizeof(fsm));

  memaudit(&au, NETAUDIT_FAST);
  int req_cap = full_events ? TCP_EVENT_RING_SIZE : METRICS_SAMPLES;
  req_cap = query_get_int(query, "n=", req_cap);
  if (req_cap > TCP_EVENT_RING_SIZE)
    req_cap = TCP_EVENT_RING_SIZE;

  int nev = tcpevents(ev_buf, req_cap, &fsm);
  if (nev < 0)
    nev = 0;

  int nst = netstat(st_buf, 32);
  if (nst < 0)
    nst = 0;

  int cc_mode = get_cc();
  if (cc_mode < 0)
    cc_mode = CC_BBR;
  int loss = get_loss_rate();
  if (loss < 0)
    loss = au.loss_rate;
  uint64 now_us = rdtime_us();

  // chon thong so ket noi hien hanh uu tien ket noi dang ESTABLISHED co rate cao
  uint32 cur_cwnd = 22400;
  uint32 cur_ssthresh = 65535;
  uint32 cur_rtt_us = 0;
  uint32 cur_min_rtt_us = 0;
  uint32 cur_kbps = 0;
  int cur_phase = 0;
  int cur_cc = cc_mode;
  int have_conn = 0;

  for (int i = 0; i < nst; i++) {
    if (st_buf[i].state == 4 || st_buf[i].state == 5 || st_buf[i].state == 7) {
      if (!have_conn || st_buf[i].delivery_rate >= cur_kbps * 1024U) {
        cur_cwnd = st_buf[i].cwnd;
        cur_ssthresh = st_buf[i].ssthresh;
        cur_rtt_us = st_buf[i].rtt_us;
        cur_min_rtt_us = st_buf[i].min_rtt_us;
        cur_kbps = st_buf[i].delivery_rate / 1024;
        cur_phase = st_buf[i].bbr_state;
        cur_cc = st_buf[i].cc_algo;
        have_conn = 1;
      }
    }
  }
  if (!have_conn && nev > 0) {
    struct tcp_event *last = &ev_buf[nev - 1];
    cur_cwnd = last->cwnd;
    cur_ssthresh = last->ssthresh;
    cur_rtt_us = last->rtt_us;
    cur_min_rtt_us = last->min_rtt_us;
    cur_kbps = last->delivery_kbps;
    cur_phase = last->bbr_state;
    cur_cc = last->cc_algo;
  }

  uint32 fast_retx_cnt = 0;
  uint32 timeout_cnt = 0;
  for (int i = 0; i < nev; i++) {
    if (ev_buf[i].event_type == TCP_EV_FAST_RETX)
      fast_retx_cnt++;
    else if (ev_buf[i].event_type == TCP_EV_TIMEOUT)
      timeout_cnt++;
  }

  uint32 fin_wait_cnt = fsm.counts[5] + fsm.counts[6] + fsm.counts[7] + fsm.counts[8] + fsm.counts[9];

  int len = 0;
  len = str_append(api_buf, API_BUF_SIZE, len, "{\"ts_ms\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, now_us / 1000);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"cc_mode\":");
  len = i64_append(api_buf, API_BUF_SIZE, len, cc_mode);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"cc_name\":\"");
  len = str_append(api_buf, API_BUF_SIZE, len, cc_algo_name(cc_mode));
  len = str_append(api_buf, API_BUF_SIZE, len, "\",\"loss_rate\":");
  len = i64_append(api_buf, API_BUF_SIZE, len, loss);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"workers\":");
  len = i64_append(api_buf, API_BUF_SIZE, len, NWORKERS);

  // thong ke bo nho mbuf (TV1)
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"mem\":{\"total\":");
  len = i64_append(api_buf, API_BUF_SIZE, len, au.mbuf_total);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"free\":");
  len = i64_append(api_buf, API_BUF_SIZE, len, au.mbuf_free);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"min_free\":");
  len = i64_append(api_buf, API_BUF_SIZE, len, au.mbuf_min_free);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"rx\":");
  len = i64_append(api_buf, API_BUF_SIZE, len, au.rx_ring_held);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"tx\":");
  len = i64_append(api_buf, API_BUF_SIZE, len, au.tx_inflight);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"rtx\":");
  len = i64_append(api_buf, API_BUF_SIZE, len, au.tcp_rtx_mbufs);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"ooo\":");
  len = i64_append(api_buf, API_BUF_SIZE, len, au.tcp_ooo_mbufs);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"arp\":");
  len = i64_append(api_buf, API_BUF_SIZE, len, au.arp_pending_mbufs);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"accounted\":");
  len = i64_append(api_buf, API_BUF_SIZE, len, au.accounted);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"leaked\":");
  len = i64_append(api_buf, API_BUF_SIZE, len, au.leaked);

  // thong ke NIC E1000
  len = str_append(api_buf, API_BUF_SIZE, len, "},\"nic\":{\"tx_pkts\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, au.tx_packets);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"tx_drop_sim\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, au.tx_loss_sim);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"rx_pkts\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, au.rx_packets);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"rx_nombuf\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, au.rx_nombuf);

  // phan bo 11 trang thai TCP FSM (TV2)
  len = str_append(api_buf, API_BUF_SIZE, len, "},\"fsm\":{\"listen\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, fsm.counts[1]);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"syn_recv\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, fsm.counts[3]);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"estab\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, fsm.counts[4]);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"fin_wait\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, fin_wait_cnt);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"time_wait\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, fsm.counts[10]);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"zombie\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, fsm.zombie);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"pcb_free\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, fsm.pcb_free);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"active\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, fsm.total_active);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"total_events\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, fsm.total_events);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"counts\":[");
  for (int i = 0; i < TCP_FSM_NUM_STATES; i++) {
    if (i > 0)
      len = str_append(api_buf, API_BUF_SIZE, len, ",");
    len = u64_append(api_buf, API_BUF_SIZE, len, fsm.counts[i]);
  }

  // thong so ket noi hien tai va hieu nang sendfile vs read/write (TV3)
  len = str_append(api_buf, API_BUF_SIZE, len, "]},\"conn\":{\"cwnd\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, cur_cwnd);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"ssthresh\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, cur_ssthresh);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"rtt_us\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, cur_rtt_us);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"min_rtt_us\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, cur_min_rtt_us);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"kbps\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, cur_kbps);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"phase\":\"");
  len = str_append(api_buf, API_BUF_SIZE, len, bbr_phase_name(cur_cc, cur_phase));
  len = str_append(api_buf, API_BUF_SIZE, len, "\",\"fast_retx\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, fast_retx_cnt);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"timeouts\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, timeout_cnt);

  len = str_append(api_buf, API_BUF_SIZE, len, "},\"perf\":{\"sendfile_cycles\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, last_sf_cycles);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"readwrite_cycles\":");
  len = u64_append(api_buf, API_BUF_SIZE, len, last_rw_cycles);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"sendfile_syscalls\":");
  len = i64_append(api_buf, API_BUF_SIZE, len, last_sf_syscalls);
  len = str_append(api_buf, API_BUF_SIZE, len, ",\"readwrite_syscalls\":");
  len = i64_append(api_buf, API_BUF_SIZE, len, last_rw_syscalls);

  // mang su kien cho bieu do live va plot_cwnd.py --url
  len = str_append(api_buf, API_BUF_SIZE, len, "},\"");
  len = str_append(api_buf, API_BUF_SIZE, len, full_events ? "events" : "samples");
  len = str_append(api_buf, API_BUF_SIZE, len, "\":[");

  for (int i = 0; i < nev; i++) {
    if (len > API_BUF_SIZE - 220)
      break;
    struct tcp_event *e = &ev_buf[i];
    if (i > 0)
      len = str_append(api_buf, API_BUF_SIZE, len, ",");
    len = str_append(api_buf, API_BUF_SIZE, len, "{\"seq\":");
    len = u64_append(api_buf, API_BUF_SIZE, len, e->seq);
    len = str_append(api_buf, API_BUF_SIZE, len, ",\"t\":");
    len = u64_append(api_buf, API_BUF_SIZE, len, e->tick_us / 1000);
    len = str_append(api_buf, API_BUF_SIZE, len, ",\"t_us\":");
    len = u64_append(api_buf, API_BUF_SIZE, len, e->tick_us);
    len = str_append(api_buf, API_BUF_SIZE, len, ",\"cc\":\"");
    len = str_append(api_buf, API_BUF_SIZE, len, cc_algo_name(e->cc_algo));
    len = str_append(api_buf, API_BUF_SIZE, len, "\",\"cwnd\":");
    len = u64_append(api_buf, API_BUF_SIZE, len, e->cwnd);
    len = str_append(api_buf, API_BUF_SIZE, len, ",\"ssthresh\":");
    len = u64_append(api_buf, API_BUF_SIZE, len, e->ssthresh);
    len = str_append(api_buf, API_BUF_SIZE, len, ",\"rtt_us\":");
    len = u64_append(api_buf, API_BUF_SIZE, len, e->rtt_us);
    len = str_append(api_buf, API_BUF_SIZE, len, ",\"min_rtt_us\":");
    len = u64_append(api_buf, API_BUF_SIZE, len, e->min_rtt_us);
    len = str_append(api_buf, API_BUF_SIZE, len, ",\"kbps\":");
    len = u64_append(api_buf, API_BUF_SIZE, len, e->delivery_kbps);
    len = str_append(api_buf, API_BUF_SIZE, len, ",\"phase\":\"");
    len = str_append(api_buf, API_BUF_SIZE, len, bbr_phase_name(e->cc_algo, e->bbr_state));
    len = str_append(api_buf, API_BUF_SIZE, len, "\",\"ev\":\"");
    len = str_append(api_buf, API_BUF_SIZE, len, tcp_ev_name(e->event_type));
    len = str_append(api_buf, API_BUF_SIZE, len, "\",\"ev_code\":");
    len = u64_append(api_buf, API_BUF_SIZE, len, e->event_type);
    len = str_append(api_buf, API_BUF_SIZE, len, "}");
  }
  len = str_append(api_buf, API_BUF_SIZE, len, "]}\n");

  send_json_response(client_fd, is_http11, keep_alive, is_head, api_buf, len);
}

// xu ly ket noi client voi ho tro http/1.1 va keep-alive
static void
handle_http_client(int client_fd)
{
  int req_count = 0;
  int keep_alive = 1;

  while (keep_alive && req_count < MAX_REQ_PER_CONN) {
    int n = read(client_fd, req_buf, sizeof(req_buf) - 1);
    if (n <= 0)
      break;
    req_buf[n] = '\0';
    req_count++;

    // kiem tra phuong thuc http: chi ho tro GET hoac HEAD
    int is_head = 0;
    int i = 0;
    if (memcmp(req_buf, "GET ", 4) == 0) {
      i = 4;
    } else if (memcmp(req_buf, "HEAD ", 5) == 0) {
      is_head = 1;
      i = 5;
    } else {
      const char *bad = "HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
      write(client_fd, bad, strlen(bad));
      break;
    }

    // bo qua khoang trang dau
    while (req_buf[i] == ' ')
      i++;

    // bo qua dau gach cheo dau tien
    while (req_buf[i] == '/')
      i++;

    // trich xuat duong dan file
    char path[64];
    int j = 0;
    while (req_buf[i] != ' ' && req_buf[i] != '?' && req_buf[i] != '\r' &&
           req_buf[i] != '\n' && req_buf[i] != '\0' && j < (int)sizeof(path) - 1) {
      path[j++] = req_buf[i++];
    }
    path[j] = '\0';

    // tach query parameter neu co (vd ?rw=1, ?n=128)
    char query[64];
    int qj = 0;
    if (req_buf[i] == '?') {
      i++;
      while (req_buf[i] != ' ' && req_buf[i] != '\r' &&
             req_buf[i] != '\n' && req_buf[i] != '\0' && qj < (int)sizeof(query) - 1) {
        query[qj++] = req_buf[i++];
      }
    }
    query[qj] = '\0';

    while (req_buf[i] != ' ' && req_buf[i] != '\r' && req_buf[i] != '\n' && req_buf[i] != '\0')
      i++;
    while (req_buf[i] == ' ')
      i++;

    // kiem tra phien ban http
    int is_http11 = (memcmp(req_buf + i, "HTTP/1.1", 8) == 0);

    // xac dinh trang thai keep-alive dua tren header
    int has_close = (find_substr_ci(req_buf, "connection: close") != 0);
    int has_keep_alive = (find_substr_ci(req_buf, "connection: keep-alive") != 0);

    if (has_close) {
      keep_alive = 0;
    } else if (has_keep_alive) {
      keep_alive = 1;
    } else if (is_http11) {
      keep_alive = 1; // http/1.1 mac dinh la keep-alive
    } else {
      keep_alive = 0; // http/1.0 mac dinh la dong ket noi
    }

    // dong ket noi neu da dat toi han so request tren 1 ket noi
    if (req_count >= MAX_REQ_PER_CONN)
      keep_alive = 0;

    // xu ly tuyen telemetry json: /api/metrics va /api/events
    if (strcmp(path, "api/metrics") == 0) {
      handle_api_metrics(client_fd, is_http11, keep_alive, is_head, query, 0);
      continue;
    }
    if (strcmp(path, "api/events") == 0) {
      handle_api_metrics(client_fd, is_http11, keep_alive, is_head, query, 1);
      continue;
    }

    // mac dinh phuc vu index.html neu truy cap goc /
    if (path[0] == '\0') {
      struct stat st;
      if (stat("index.html", &st) == 0)
        strcpy(path, "index.html");
      else
        strcpy(path, "README");
    }

    // xu ly yeu cau /favicon.ico: tra ve 204 No Content de trinh duyet khong bao loi 404
    if (strcmp(path, "favicon.ico") == 0) {
      char hdr[256];
      int hlen = 0;
      if (is_http11) {
        hlen = str_append(hdr, sizeof(hdr), hlen, "HTTP/1.1 204 No Content\r\nContent-Length: 0\r\nConnection: ");
        hlen = str_append(hdr, sizeof(hdr), hlen, keep_alive ? "keep-alive\r\n\r\n" : "close\r\n\r\n");
      } else {
        hlen = str_append(hdr, sizeof(hdr), hlen, "HTTP/1.0 204 No Content\r\nContent-Length: 0\r\n\r\n");
      }
      write(client_fd, hdr, hlen);
      continue;
    }

    // mo file tren he thong file xv6
    int file_fd = open(path, O_RDONLY);
    if (file_fd < 0) {
      char hdr[256];
      int hlen = 0;
      const char *body = "404 Not Found";
      int blen = strlen(body);
      if (is_http11) {
        hlen = str_append(hdr, sizeof(hdr), hlen, "HTTP/1.1 404 Not Found\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Length: ");
        hlen = u64_append(hdr, sizeof(hdr), hlen, (uint64)blen);
        hlen = str_append(hdr, sizeof(hdr), hlen, "\r\nConnection: ");
        hlen = str_append(hdr, sizeof(hdr), hlen, keep_alive ? "keep-alive\r\n\r\n" : "close\r\n\r\n");
      } else {
        hlen = str_append(hdr, sizeof(hdr), hlen, "HTTP/1.0 404 Not Found\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Length: ");
        hlen = u64_append(hdr, sizeof(hdr), hlen, (uint64)blen);
        hlen = str_append(hdr, sizeof(hdr), hlen, "\r\n\r\n");
      }
      write(client_fd, hdr, hlen);
      if (!is_head)
        write(client_fd, body, blen);
      continue;
    }

    // lay thong tin kich thuoc file de dien Content-Length
    struct stat st;
    if (fstat(file_fd, &st) < 0)
      st.size = 0;

    // tao header phan hoi 200 OK
    char hdr[512];
    int hlen = 0;
    if (is_http11) {
      hlen = str_append(hdr, sizeof(hdr), hlen, "HTTP/1.1 200 OK\r\nContent-Type: ");
    } else {
      hlen = str_append(hdr, sizeof(hdr), hlen, "HTTP/1.0 200 OK\r\nContent-Type: ");
    }
    hlen = str_append(hdr, sizeof(hdr), hlen, get_mime_type(path));
    hlen = str_append(hdr, sizeof(hdr), hlen, "\r\nContent-Length: ");
    hlen = u64_append(hdr, sizeof(hdr), hlen, (uint64)st.size);
    if (is_http11) {
      hlen = str_append(hdr, sizeof(hdr), hlen, "\r\nConnection: ");
      hlen = str_append(hdr, sizeof(hdr), hlen, keep_alive ? "keep-alive" : "close");
    }
    hlen = str_append(hdr, sizeof(hdr), hlen, "\r\n\r\n");

    // gui toan bo header trong mot lan write duy nhat
    if (write_all(client_fd, hdr, hlen) < 0) {
      close(file_fd);
      break;
    }

    // truyen noi dung file: mac dinh dung zero-copy sendfile, hoac read/write khi co -r hoac ?rw=1
    if (!is_head) {
      int use_rw = force_rw || query_has_flag(query, "rw=1");
      int measure = bench_log || (st.size >= 65536);
      uint64 cyc_start = measure ? cpucycles() : 0;
      int n_syscalls = 0;
      int used_sendfile = 0;

      if (!use_rw) {
        int sent = sendfile(client_fd, file_fd, 0, st.size);
        if (sent >= 0) {
          used_sendfile = 1;
          n_syscalls = 1;
        }
      }

      if (!used_sendfile) {
        // doc tung khoi tu dia len user-space roi ghi xuong socket
        int bytes_read;
        while ((bytes_read = read(file_fd, file_buf, sizeof(file_buf))) > 0) {
          n_syscalls++;
          int bytes_sent = 0;
          while (bytes_sent < bytes_read) {
            int w = write(client_fd, file_buf + bytes_sent, bytes_read - bytes_sent);
            n_syscalls++;
            if (w <= 0)
              break;
            bytes_sent += w;
          }
          if (bytes_sent < bytes_read)
            break;
        }
      }

      if (measure && st.size > 0) {
        uint64 cyc_used = cpucycles() - cyc_start;
        if (st.size >= 65536) {
          if (used_sendfile) {
            last_sf_cycles = cyc_used;
            last_sf_syscalls = n_syscalls;
          } else {
            last_rw_cycles = cyc_used;
            last_rw_syscalls = n_syscalls;
          }
        }
        if (bench_log) {
          printf("[bench] mode=%s file=%s bytes=%d syscalls=%d cycles=%lu\n",
                 used_sendfile ? "sendfile" : "readwrite",
                 path, (int)st.size, n_syscalls, cyc_used);
        }
      }
    }

    close(file_fd);
  }

  close(client_fd);
}

// vong lap phuc vu cua tung worker process
static void
worker_loop(int listen_fd)
{
  while (1) {
    int client_fd = accept(listen_fd);
    if (client_fd < 0)
      continue;
    handle_http_client(client_fd);
  }
}

int
main(int argc, char *argv[])
{
  int port = HTTP_PORT;
  for (int i = 1; i < argc; i++) {
    if (strcmp(argv[i], "-r") == 0) {
      force_rw = 1;
    } else if (strcmp(argv[i], "-b") == 0) {
      bench_log = 1;
    } else {
      int p = atoi(argv[i]);
      if (p > 0)
        port = p;
    }
  }

  printf("httpd: port %d\n", port);

  int listen_fd = socket(AF_INET, SOCK_STREAM, 0);
  if (listen_fd < 0) {
    printf("httpd: socket failed\n");
    exit(1);
  }

  if (bind(listen_fd, INADDR_ANY, port) < 0) {
    printf("httpd: bind failed\n");
    close(listen_fd);
    exit(1);
  }

  if (listen(listen_fd, BACKLOG) < 0) {
    printf("httpd: listen failed\n");
    close(listen_fd);
    exit(1);
  }

  // khoi tao pre-fork worker pool
  int workers_started = 0;
  for (int i = 0; i < NWORKERS; i++) {
    int pid = fork();
    if (pid < 0) {
      printf("httpd: fork failed\n");
      break;
    }
    if (pid == 0) {
      // tien trinh con: vao vong lap lang nghe va phuc vu
      worker_loop(listen_fd);
      exit(0);
    }
    workers_started++;
  }

  // neu khong the fork bat ky worker nao, tien trinh cha tu phuc vu
  if (workers_started == 0) {
    worker_loop(listen_fd);
    exit(0);
  }

  // tien trinh cha: giam sat va tu dong hoi sinh neu co worker bi loi
  while (1) {
    int status;
    int dead_pid = wait(&status);
    if (dead_pid > 0) {
      int new_pid = fork();
      if (new_pid == 0) {
        worker_loop(listen_fd);
        exit(0);
      }
    }
  }

  exit(0);
}
