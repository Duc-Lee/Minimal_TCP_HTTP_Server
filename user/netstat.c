// cong cu netstat xem bang ket noi tcp va trang thai pcb

#include "kernel/types.h"
#include "user/user.h"

static const char *state_names[] = {
  "CLOSED",
  "LISTEN",
  "SYN_SENT",
  "SYN_RCVD",
  "ESTABLISHED",
  "FIN_WAIT_1",
  "FIN_WAIT_2",
  "CLOSE_WAIT",
  "CLOSING",
  "LAST_ACK",
  "TIME_WAIT"
};

// in chuoi va dem them khoang trang cho du do rong width
static void
print_pad(const char *s, int width)
{
  int len = strlen(s);
  printf("%s", s);
  for (int i = len; i < width; i++)
    printf(" ");
}

// chuyen so nguyen thanh chuoi thap phan
static void
itoa(int n, char *buf)
{
  char tmp[16];
  int i = 0, j = 0;
  if (n == 0) {
    buf[0] = '0';
    buf[1] = '\0';
    return;
  }
  int neg = 0;
  if (n < 0) {
    neg = 1;
    n = -n;
  }
  while (n > 0) {
    tmp[i++] = (n % 10) + '0';
    n /= 10;
  }
  if (neg)
    tmp[i++] = '-';
  while (i > 0)
    buf[j++] = tmp[--i];
  buf[j] = '\0';
}

static int
u64_to_str(uint64 n, char *buf)
{
  char tmp[24];
  int i = 0, j = 0;
  if (n == 0) {
    buf[0] = '0';
    buf[1] = '\0';
    return 1;
  }
  while (n > 0) {
    tmp[i++] = (char)((n % 10) + '0');
    n /= 10;
  }
  while (i > 0)
    buf[j++] = tmp[--i];
  buf[j] = '\0';
  return j;
}

static void
print_u64_pad(uint64 n, int width)
{
  char buf[24];
  u64_to_str(n, buf);
  print_pad(buf, width);
}

#define OB_CAP 2048
struct out_buf {
  char data[OB_CAP];
  int len;
};

static void
ob_flush(struct out_buf *ob)
{
  if (ob->len > 0) {
    write(1, ob->data, ob->len);
    ob->len = 0;
  }
}

static void
ob_puts(struct out_buf *ob, const char *s)
{
  while (*s) {
    if (ob->len >= OB_CAP)
      ob_flush(ob);
    ob->data[ob->len++] = *s++;
  }
}

static void
ob_put_u64(struct out_buf *ob, uint64 n)
{
  char buf[24];
  u64_to_str(n, buf);
  ob_puts(ob, buf);
}

// format dia chi ip:port thanh chuoi
static void
format_endpoint(char *buf, uint32 ip, uint16 port)
{
  char pbuf[16];
  itoa(port, pbuf);

  if (ip == 0) {
    char *prefix = "0.0.0.0:";
    int i = 0;
    while (prefix[i]) {
      buf[i] = prefix[i];
      i++;
    }
    if (port == 0) {
      buf[i++] = '*';
      buf[i] = '\0';
    } else {
      int j = 0;
      while (pbuf[j])
        buf[i++] = pbuf[j++];
      buf[i] = '\0';
    }
    return;
  }

  char b0[8], b1[8], b2[8], b3[8];
  itoa((ip >> 24) & 0xff, b0);
  itoa((ip >> 16) & 0xff, b1);
  itoa((ip >> 8) & 0xff, b2);
  itoa(ip & 0xff, b3);

  int idx = 0;
  for (int j = 0; b0[j]; j++) buf[idx++] = b0[j];
  buf[idx++] = '.';
  for (int j = 0; b1[j]; j++) buf[idx++] = b1[j];
  buf[idx++] = '.';
  for (int j = 0; b2[j]; j++) buf[idx++] = b2[j];
  buf[idx++] = '.';
  for (int j = 0; b3[j]; j++) buf[idx++] = b3[j];
  buf[idx++] = ':';
  for (int j = 0; pbuf[j]; j++) buf[idx++] = pbuf[j];
  buf[idx] = '\0';
}

static const char *
ev_name(uint8 code)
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

static const char *
cc_name(uint8 algo)
{
  if (algo == CC_BBR)
    return "BBR";
  if (algo == CC_BASIC)
    return "BASIC";
  return "RENO";
}

static const char *
phase_name(uint8 algo, uint8 ph)
{
  static const char *names[] = { "STARTUP", "DRAIN", "PROBE_BW", "PROBE_RTT" };
  if (algo != CC_BBR)
    return "NONE";
  if (ph < (uint8)(sizeof(names) / sizeof(names[0])))
    return names[ph];
  return "NONE";
}

// Doc va hien thi su kien cwnd ring buffer & phan bo 11 trang thai FSM
static void
print_events_report(int cap, int as_json)
{
  if (cap <= 0)
    cap = 128;
  if (cap > TCP_EVENT_RING_SIZE)
    cap = TCP_EVENT_RING_SIZE;

  struct tcp_event *evs =
      (struct tcp_event *)malloc((uint)(sizeof(struct tcp_event) * cap));
  if (!evs) {
    printf("netstat: out of memory\n");
    exit(1);
  }

  struct tcp_fsm_counts fsm;
  int n = tcpevents(evs, cap, &fsm);
  if (n < 0) {
    free(evs);
    printf("netstat: cannot read tcpevents\n");
    exit(1);
  }

  if (as_json) {
    // Buffer theo lo 2KB de tranh goi 40.000+ syscall write(1, &c, 1) qua UART
    struct out_buf *ob = (struct out_buf *)malloc(sizeof(*ob));
    if (!ob) {
      free(evs);
      printf("netstat: out of memory\n");
      exit(1);
    }
    ob->len = 0;
    ob_puts(ob, "{\"total_events\":");
    ob_put_u64(ob, fsm.total_events);
    ob_puts(ob, ",\"active\":");
    ob_put_u64(ob, fsm.total_active);
    ob_puts(ob, ",\"pcb_free\":");
    ob_put_u64(ob, fsm.pcb_free);
    ob_puts(ob, ",\"zombie\":");
    ob_put_u64(ob, fsm.zombie);
    ob_puts(ob, ",\"fsm\":[");
    for (int i = 0; i < TCP_FSM_NUM_STATES; i++) {
      if (i) ob_puts(ob, ",");
      ob_put_u64(ob, fsm.counts[i]);
    }
    ob_puts(ob, "],\"events\":[");
    for (int i = 0; i < n; i++) {
      struct tcp_event *e = &evs[i];
      if (i) ob_puts(ob, ",");
      ob_puts(ob, "{\"seq\":"); ob_put_u64(ob, e->seq);
      ob_puts(ob, ",\"t_us\":"); ob_put_u64(ob, e->tick_us);
      ob_puts(ob, ",\"cc\":\""); ob_puts(ob, cc_name(e->cc_algo));
      ob_puts(ob, "\",\"phase\":\""); ob_puts(ob, phase_name(e->cc_algo, e->bbr_state));
      ob_puts(ob, "\",\"ev\":\""); ob_puts(ob, ev_name(e->event_type));
      ob_puts(ob, "\",\"cwnd\":"); ob_put_u64(ob, e->cwnd);
      ob_puts(ob, ",\"ssthresh\":"); ob_put_u64(ob, e->ssthresh);
      ob_puts(ob, ",\"rtt_us\":"); ob_put_u64(ob, e->rtt_us);
      ob_puts(ob, ",\"min_rtt_us\":"); ob_put_u64(ob, e->min_rtt_us);
      ob_puts(ob, ",\"kbps\":"); ob_put_u64(ob, e->delivery_kbps);
      ob_puts(ob, ",\"lport\":"); ob_put_u64(ob, e->local_port);
      ob_puts(ob, ",\"rport\":"); ob_put_u64(ob, e->remote_port);
      ob_puts(ob, "}");
    }
    ob_puts(ob, "]}\n");
    ob_flush(ob);
    free(ob);
    free(evs);
    return;
  }

  printf("=== TCP FSM DISTRIBUTION (active=%u, free=%u, zombie=%u, total_events=%u) ===\n",
         fsm.total_active, fsm.pcb_free, fsm.zombie, fsm.total_events);
  for (int i = 0; i < TCP_FSM_NUM_STATES; i++) {
    if (fsm.counts[i] > 0 || i == 0 || i == 1 || i == 4 || i == 10) {
      printf("  ");
      print_pad(state_names[i], 13);
      printf(": %u\n", fsm.counts[i]);
    }
  }
  printf("\n=== KERNEL CWND EVENT RING BUFFER (showing %d/%d) ===\n",
         n, TCP_EVENT_RING_SIZE);
  print_pad("SEQ", 6);
  print_pad("TIME_US", 12);
  print_pad("CC", 6);
  print_pad("PHASE", 11);
  print_pad("EVENT", 15);
  print_pad("CWND", 8);
  print_pad("SSTH", 8);
  print_pad("RTT_US", 8);
  print_pad("KB/S", 8);
  printf("\n");
  for (int i = 0; i < n; i++) {
    struct tcp_event *e = &evs[i];
    print_u64_pad(e->seq, 6);
    print_u64_pad(e->tick_us, 12);
    print_pad(cc_name(e->cc_algo), 6);
    print_pad(phase_name(e->cc_algo, e->bbr_state), 11);
    print_pad(ev_name(e->event_type), 15);
    print_u64_pad(e->cwnd, 8);
    print_u64_pad(e->ssthresh, 8);
    print_u64_pad(e->rtt_us, 8);
    print_u64_pad(e->delivery_kbps, 8);
    printf("\n");
  }
  free(evs);
}

int
main(int argc, char *argv[])
{
  // co -d de yeu cau kernel dump truc tiep ra console
  if (argc > 1 && strcmp(argv[1], "-d") == 0) {
    netstat(0, 0);
    exit(0);
  }
  // co -t de chay tu kiem thu tinh huong bien FSM, goi rac va TIME_WAIT
  if (argc > 1 && strcmp(argv[1], "-t") == 0) {
    int rc = netstat(0, -1);
    printf("netstat -t: %s\n", rc == 0 ? "PASS" : "FAIL");
    exit(rc == 0 ? 0 : 1);
  }
  // co -E (tuan 7 TV2): chay tu kiem thu ring buffer su kien & FSM trong kernel
  if (argc > 1 && strcmp(argv[1], "-E") == 0) {
    int rc = tcpevents(0, -1, 0);
    printf("netstat -E: %s\n", rc == 0 ? "PASS" : "FAIL");
    exit(rc == 0 ? 0 : 1);
  }
  // co -e (tuan 7 TV2): doc chuoi su kien cwnd & thong ke 11 trang thai FSM
  if (argc > 1 && strcmp(argv[1], "-e") == 0) {
    int cap = 128;
    int as_json = 0;
    for (int i = 2; i < argc; i++) {
      if (strcmp(argv[i], "-j") == 0)
        as_json = 1;
      else
        cap = atoi(argv[i]);
    }
    print_events_report(cap, as_json);
    exit(0);
  }

  struct tcp_stat stats[32];
  int count = netstat(stats, 32);

  if (count < 0) {
    printf("netstat: cannot read tcp stats\n");
    exit(1);
  }

  print_pad("Proto", 6);
  print_pad("Recv-Q", 8);
  print_pad("Send-Q", 8);
  print_pad("Local Address", 22);
  print_pad("Foreign Address", 22);
  print_pad("State", 13);
  print_pad("CWND", 8);
  print_pad("SSTHRESH", 10);
  print_pad("RTT", 6);
  print_pad("RTO", 6);
  printf("\n");

  char local_str[32];
  char remote_str[32];
  char num_buf[16];

  for (int i = 0; i < count; i++) {
    print_pad("tcp", 6);

    // Recv-Q
    itoa(0, num_buf);
    print_pad(num_buf, 8);

    // Send-Q (in-flight bytes = snd_nxt - snd_una)
    int send_q = (int)(stats[i].snd_nxt - stats[i].snd_una);
    if (send_q < 0 || stats[i].state == 1) // TCP_LISTEN
      send_q = 0;
    itoa(send_q, num_buf);
    print_pad(num_buf, 8);

    // Local Address
    format_endpoint(local_str, stats[i].local_ip, stats[i].local_port);
    print_pad(local_str, 22);

    // Foreign Address
    format_endpoint(remote_str, stats[i].remote_ip, stats[i].remote_port);
    print_pad(remote_str, 22);

    // State
    const char *st = (stats[i].state >= 0 && stats[i].state <= 10)
                     ? state_names[stats[i].state]
                     : "UNKNOWN";
    print_pad(st, 13);

    // CWND, SSTHRESH, RTT, RTO
    if (stats[i].state == 1) { // LISTEN
      print_pad("-", 8);
      print_pad("-", 10);
      print_pad("-", 6);
      print_pad("-", 6);
    } else {
      itoa(stats[i].cwnd, num_buf);
      print_pad(num_buf, 8);

      itoa(stats[i].ssthresh, num_buf);
      print_pad(num_buf, 10);

      itoa(stats[i].rtt, num_buf);
      print_pad(num_buf, 6);

      itoa(stats[i].rto, num_buf);
      print_pad(num_buf, 6);
    }
    printf("\n");
  }

  exit(0);
}
