// cong cu kiem toan bo nho & giam sat telemetry ngan xep mang (tuan 6 & 7 - TV1)
//
// chung minh "zero memory leak": moi mbuf trong pool phai nam o dung mot noi:
//   free_list | rx ring e1000 | tx ring e1000 | arp pending_queue |
//   tcp retransmit_q | tcp ooo_queue
// o trang thai nghi (moi ket noi da dong):
//   mbuf_free_count + rx_ring == NMBUF, leaked == 0, khong co pcb zombie.
//
// cach dung:
//   memaudit                 kiem toan 1 lan, in bien ban day du
//   memaudit -f              xoa sach bang arp truoc khi kiem toan
//   memaudit -k              nho kernel in bien ban ra console (printk)
//   memaudit -j              xuat 1 dong JSON gon (L2/L3/mbuf/TCP telemetry)
//   memaudit -w <giay>       cho toi da <giay> de ngan xep ve trang thai nghi
//                            roi chot bien ban (tuong thich kiem thu tuan 6)
//   memaudit -q <giay>       tuong duong -w <giay> (cho trang thai nghi)
//   memaudit -w              che do giam sat truc quan lien tuc (thanh mau ANSI
//                            512 mbuf, polling 300ms bang NETAUDIT_FAST)
//   memaudit -w -n <N>       giam sat lien tuc N khung hinh (0 = vo han)
//   memaudit -w -i <ticks>   chu ky polling (1 tick = 100ms, mac dinh 3 = 300ms)
//   memaudit -w -j [-n N]    xuat chuoi NDJSON lien tuc cho script/Web UI
//   memaudit -w -C           khong xoa man hinh ANSI giua cac khung hinh
//   memaudit -W [N]          ten goi khac cua che do giam sat truc quan (-w)
// tra ve exit(0) neu PASS, exit(1) neu FAIL.

#include "kernel/types.h"
#include "user/user.h"

#define WAIT_POLL_TICKS   5  // 0.5s trong che do cho nghi (tuan 6)
#define WATCH_DEF_TICKS   3  // 300ms chu ky polling mac dinh (tuan 7)
#define WATCH_DEF_FRAMES  30 // ~9s mac dinh de khong treo trong script
#define BAR_WIDTH         32
#define OB_CAP            2048

// ma mau ANSI cho console xv6
#define ANSI_RESET  "\033[0m"
#define ANSI_BOLD   "\033[1m"
#define ANSI_RED    "\033[31m"
#define ANSI_GREEN  "\033[32m"
#define ANSI_YELLOW "\033[33m"
#define ANSI_CYAN   "\033[36m"
#define ANSI_CLEAR  "\033[2J\033[H"

// ky tu khoi UTF-8 cho thanh bieu do ANSI
#define BLK_FULL "\xe2\x96\x88"
#define BLK_DIM  "\xe2\x96\x91"

// buffer gom lo output de giam so lan goi syscall write() qua UART
static struct {
  char data[OB_CAP];
  int  len;
} ob;

static void
ob_flush(void)
{
  if (ob.len > 0) {
    write(1, ob.data, ob.len);
    ob.len = 0;
  }
}

static void
ob_putc(char c)
{
  if (ob.len >= OB_CAP)
    ob_flush();
  ob.data[ob.len++] = c;
}

static void
ob_puts(const char *s)
{
  while (*s) {
    if (ob.len >= OB_CAP)
      ob_flush();
    ob.data[ob.len++] = *s++;
  }
}

static void
ob_put_u64(uint64 n)
{
  char buf[24];
  int i = 0;

  if (n == 0) {
    ob_putc('0');
    return;
  }
  while (n > 0) {
    buf[i++] = '0' + (char)(n % 10);
    n /= 10;
  }
  while (i > 0)
    ob_putc(buf[--i]);
}

static void
ob_put_i64(long n)
{
  if (n < 0) {
    ob_putc('-');
    ob_put_u64((uint64)(-n));
  } else {
    ob_put_u64((uint64)n);
  }
}

static void
ob_put_int_rpad(int val, int width)
{
  char buf[20];
  int neg = 0;
  uint64 u;
  int len = 0;

  if (val < 0) {
    neg = 1;
    u = (uint64)(-(long)val);
  } else {
    u = (uint64)val;
  }

  if (u == 0) {
    buf[len++] = '0';
  } else {
    while (u > 0) {
      buf[len++] = '0' + (char)(u % 10);
      u /= 10;
    }
  }
  if (neg)
    buf[len++] = '-';

  for (int i = len; i < width; i++)
    ob_putc(' ');
  while (len > 0)
    ob_putc(buf[--len]);
}

// in ty le phan tram dang " 88.3%" hoac "100.0%" (khong dung so thuc)
static void
ob_put_pct10(int val, int total)
{
  int pct10 = 0;
  if (total > 0 && val > 0)
    pct10 = (val * 1000 + total / 2) / total;
  if (pct10 > 1000)
    pct10 = 1000;

  int whole = pct10 / 10;
  int frac = pct10 % 10;
  if (whole < 10)
    ob_putc(' ');
  if (whole < 100)
    ob_putc(' ');
  ob_put_i64(whole);
  ob_putc('.');
  ob_put_i64(frac);
  ob_putc('%');
}

static int
is_uint_str(const char *s)
{
  if (!s || !*s)
    return 0;
  for (int i = 0; s[i]; i++) {
    if (s[i] < '0' || s[i] > '9')
      return 0;
  }
  return 1;
}

// ngan xep da "nghi": khong con mbuf dang bay va khong con ket noi song.
// TIME_WAIT duoc chap nhan vi khong giu mbuf nao va se tu thu hoi sau 2 MSL.
static int
quiescent(struct net_audit *a)
{
  return a->leaked == 0 && a->tcp_zombie == 0 && a->tcp_rtx_mbufs == 0 &&
         a->tcp_ooo_mbufs == 0 && a->tx_inflight == 0 &&
         a->arp_pending_mbufs == 0 && a->tcp_conns == a->tcp_time_wait;
}

// tinh chi so delta giua 2 lan chup (phuc vu toc do KB/s va dem su kien)
struct delta_stats {
  uint64 tx_kbps;
  uint64 rx_kbps;
  uint   tx_drop_delta;
  uint   rto_backoff_delta;
};

static void
compute_delta(struct net_audit *cur, struct net_audit *prev, int has_prev,
              struct delta_stats *d)
{
  memset(d, 0, sizeof(*d));
  if (!has_prev || cur->ts_us <= prev->ts_us)
    return;

  uint64 dt_us = cur->ts_us - prev->ts_us;
  if (dt_us == 0)
    return;

  if (cur->tx_bytes >= prev->tx_bytes) {
    uint64 dtx = cur->tx_bytes - prev->tx_bytes;
    // KB/s = (dtx * 1000000 / 1024) / dt_us = (dtx * 976) / dt_us (lam tron)
    d->tx_kbps = (dtx * 1000000ULL) / (dt_us * 1024ULL);
  }
  if (cur->rx_bytes >= prev->rx_bytes) {
    uint64 drx = cur->rx_bytes - prev->rx_bytes;
    d->rx_kbps = (drx * 1000000ULL) / (dt_us * 1024ULL);
  }
  if (cur->tx_loss_sim >= prev->tx_loss_sim)
    d->tx_drop_delta = cur->tx_loss_sim - prev->tx_loss_sim;
  if (cur->rto_backoff_count >= prev->rto_backoff_count)
    d->rto_backoff_delta = cur->rto_backoff_count - prev->rto_backoff_count;
}

// chon mau ANSI theo nguong free (tuan 7):
//   Xanh la (> 50%), Vang (20%..50%), Do (< 20% hoac ro ri / zombie)
static const char *
free_color(struct net_audit *a, int severe_fault)
{
  if (severe_fault || a->mbuf_total <= 0)
    return ANSI_RED;
  if (a->mbuf_free * 5 < a->mbuf_total)
    return ANSI_RED;
  if (a->mbuf_free * 2 <= a->mbuf_total)
    return ANSI_YELLOW;
  return ANSI_GREEN;
}

static void
draw_mbuf_bar(const char *label, const char *color, int val, int total)
{
  int filled = 0;
  if (total > 0 && val > 0) {
    filled = (val * BAR_WIDTH + total / 2) / total;
    if (filled == 0)
      filled = 1; // hien thi it nhat 1 khoi khi val > 0 de de quan sat
  }
  if (filled > BAR_WIDTH)
    filled = BAR_WIDTH;

  ob_puts("  ");
  ob_puts(label);
  ob_puts(" [");
  ob_puts(color);
  for (int i = 0; i < filled; i++)
    ob_puts(BLK_FULL);
  ob_puts(ANSI_RESET);
  for (int i = filled; i < BAR_WIDTH; i++)
    ob_puts(BLK_DIM);
  ob_puts("] ");
  ob_put_int_rpad(val, 3);
  ob_putc('/');
  ob_put_i64(total);
  ob_puts(" (");
  ob_put_pct10(val, total);
  ob_puts(")\n");
}

// ve man hinh giam sat truc quan ANSI 512 mbuf + telemetry L2/L3 (memaudit -w)
static void
render_watch_ansi(struct net_audit *a, struct delta_stats *d, int frame,
                  int do_clear)
{
  int tx_rtx = a->tx_inflight + a->tcp_rtx_mbufs;
  int quiet = (a->tcp_conns == a->tcp_time_wait && a->tx_inflight == 0 &&
               a->tcp_rtx_mbufs == 0 && a->tcp_ooo_mbufs == 0 &&
               a->arp_pending_mbufs == 0);
  int fault = (a->tcp_zombie != 0 || a->mbuf_bad != 0 ||
               a->mbuf_double_free != 0 || (quiet && a->leaked != 0));
  const char *hdr_col = free_color(a, fault);
  const char *st_col = fault ? ANSI_RED : (a->leaked == 0 ? ANSI_GREEN : ANSI_YELLOW);
  const char *st_txt = fault ? "FAIL" : (a->leaked == 0 ? "PASS" : "ACTIVE");

  if (do_clear)
    ob_puts(ANSI_CLEAR);

  ob_puts(ANSI_BOLD);
  ob_puts(hdr_col);
  ob_puts("[memaudit -w]");
  ob_puts(ANSI_RESET);
  ob_puts(" Frame ");
  ob_put_i64(frame);
  ob_puts(" | Loss: ");
  if (a->loss_rate > 0)
    ob_puts(ANSI_YELLOW);
  ob_put_i64(a->loss_rate);
  ob_putc('%');
  if (a->loss_rate > 0)
    ob_puts(ANSI_RESET);
  ob_puts(" | Accounted: ");
  ob_put_i64(a->accounted);
  ob_putc('/');
  ob_put_i64(a->mbuf_total);
  ob_puts(" | Min Free: ");
  ob_put_i64(a->mbuf_min_free);
  ob_puts(" | LEAK: ");
  ob_puts(st_col);
  ob_put_i64(a->leaked);
  ob_puts(" (");
  ob_puts(st_txt);
  ob_puts(")");
  ob_puts(ANSI_RESET);
  ob_putc('\n');

  draw_mbuf_bar("FREE  ", free_color(a, fault), a->mbuf_free, a->mbuf_total);
  draw_mbuf_bar("RX_RNG", ANSI_CYAN, a->rx_ring_held, a->mbuf_total);
  draw_mbuf_bar("TX/RTX",
                tx_rtx == 0 ? ANSI_GREEN : (tx_rtx <= 64 ? ANSI_YELLOW : ANSI_RED),
                tx_rtx, a->mbuf_total);
  draw_mbuf_bar("OOO   ", a->tcp_ooo_mbufs == 0 ? ANSI_GREEN : ANSI_YELLOW,
                a->tcp_ooo_mbufs, a->mbuf_total);
  draw_mbuf_bar("ARP   ", a->arp_pending_mbufs == 0 ? ANSI_GREEN : ANSI_YELLOW,
                a->arp_pending_mbufs, a->mbuf_total);

  ob_puts("NIC  : TX ");
  ob_put_u64(d->tx_kbps);
  ob_puts(" KB/s (");
  ob_put_u64(a->tx_packets);
  ob_puts(" pkts, ");
  ob_put_u64(a->tx_bytes);
  ob_puts(" B) | RX ");
  ob_put_u64(d->rx_kbps);
  ob_puts(" KB/s (");
  ob_put_u64(a->rx_packets);
  ob_puts(" pkts, ");
  ob_put_u64(a->rx_bytes);
  ob_puts(" B)\n");

  ob_puts("DROP : loss_sim=");
  ob_put_u64(a->tx_loss_sim);
  ob_puts(" (+");
  ob_put_u64(d->tx_drop_delta);
  ob_puts(") | tx_full=");
  ob_put_u64(a->tx_ring_full);
  ob_puts(" | rx_nombuf=");
  ob_put_u64(a->rx_nombuf);
  ob_puts(" | rx_peak=");
  ob_put_i64(a->rx_ring_peak);
  ob_puts("/32 | tx_peak=");
  ob_put_i64(a->tx_inflight_max);
  ob_puts("/32\n");

  ob_puts("L3/4 : arp_valid=");
  ob_put_i64(a->arp_valid);
  ob_puts(" arp_res=");
  ob_put_u64(a->arp_resolve_count);
  ob_puts(" arp_miss=");
  ob_put_u64(a->arp_miss_count);
  ob_puts(" | rto_backoff=");
  ob_put_u64(a->rto_backoff_count);
  ob_puts(" (+");
  ob_put_u64(d->rto_backoff_delta);
  ob_puts(")\n");

  ob_puts("TCP  : pcb_free=");
  ob_put_i64(a->tcp_pcb_free);
  ob_putc('/');
  ob_put_i64(a->tcp_pcb_total);
  ob_puts(" listen=");
  ob_put_i64(a->tcp_listen);
  ob_puts(" conns=");
  ob_put_i64(a->tcp_conns);
  ob_puts(" tw=");
  ob_put_i64(a->tcp_time_wait);
  ob_puts(" zombie=");
  ob_put_i64(a->tcp_zombie);
  ob_puts(" | rtx=");
  ob_put_i64(a->tcp_rtx_mbufs);
  ob_puts(" ooo=");
  ob_put_i64(a->tcp_ooo_mbufs);
  ob_putc('\n');

  ob_flush();
}

// xuat 1 dong JSON gon (dung chung cho memaudit -j va memaudit -w -j)
static void
render_json(struct net_audit *a, struct delta_stats *d)
{
  ob_puts("{\"ts_us\":");
  ob_put_u64(a->ts_us);
  ob_puts(",\"ts_ms\":");
  ob_put_u64(a->ts_us / 1000ULL);
  ob_puts(",\"loss_rate\":");
  ob_put_i64(a->loss_rate);

  ob_puts(",\"mem\":{\"total\":");
  ob_put_i64(a->mbuf_total);
  ob_puts(",\"free\":");
  ob_put_i64(a->mbuf_free);
  ob_puts(",\"walk\":");
  ob_put_i64(a->mbuf_free_walk);
  ob_puts(",\"min_free\":");
  ob_put_i64(a->mbuf_min_free);
  ob_puts(",\"rx\":");
  ob_put_i64(a->rx_ring_held);
  ob_puts(",\"tx\":");
  ob_put_i64(a->tx_inflight);
  ob_puts(",\"rtx\":");
  ob_put_i64(a->tcp_rtx_mbufs);
  ob_puts(",\"ooo\":");
  ob_put_i64(a->tcp_ooo_mbufs);
  ob_puts(",\"arp\":");
  ob_put_i64(a->arp_pending_mbufs);
  ob_puts(",\"accounted\":");
  ob_put_i64(a->accounted);
  ob_puts(",\"leaked\":");
  ob_put_i64(a->leaked);
  ob_puts(",\"alloc_fail\":");
  ob_put_u64(a->mbuf_alloc_fail);
  ob_puts(",\"double_free\":");
  ob_put_u64(a->mbuf_double_free);

  ob_puts("},\"nic\":{\"tx_pkts\":");
  ob_put_u64(a->tx_packets);
  ob_puts(",\"tx_bytes\":");
  ob_put_u64(a->tx_bytes);
  ob_puts(",\"tx_kbps\":");
  ob_put_u64(d->tx_kbps);
  ob_puts(",\"tx_drop_sim\":");
  ob_put_u64(a->tx_loss_sim);
  ob_puts(",\"tx_drop_delta\":");
  ob_put_u64(d->tx_drop_delta);
  ob_puts(",\"tx_ring_full\":");
  ob_put_u64(a->tx_ring_full);
  ob_puts(",\"tx_peak\":");
  ob_put_i64(a->tx_inflight_max);
  ob_puts(",\"rx_pkts\":");
  ob_put_u64(a->rx_packets);
  ob_puts(",\"rx_bytes\":");
  ob_put_u64(a->rx_bytes);
  ob_puts(",\"rx_kbps\":");
  ob_put_u64(d->rx_kbps);
  ob_puts(",\"rx_nombuf\":");
  ob_put_u64(a->rx_nombuf);
  ob_puts(",\"rx_peak\":");
  ob_put_i64(a->rx_ring_peak);

  ob_puts("},\"arp\":{\"valid\":");
  ob_put_i64(a->arp_valid);
  ob_puts(",\"pending_entries\":");
  ob_put_i64(a->arp_pending_entries);
  ob_puts(",\"pending_mbufs\":");
  ob_put_i64(a->arp_pending_mbufs);
  ob_puts(",\"resolve\":");
  ob_put_u64(a->arp_resolve_count);
  ob_puts(",\"miss\":");
  ob_put_u64(a->arp_miss_count);

  ob_puts("},\"tcp\":{\"pcb_total\":");
  ob_put_i64(a->tcp_pcb_total);
  ob_puts(",\"pcb_free\":");
  ob_put_i64(a->tcp_pcb_free);
  ob_puts(",\"listen\":");
  ob_put_i64(a->tcp_listen);
  ob_puts(",\"conns\":");
  ob_put_i64(a->tcp_conns);
  ob_puts(",\"time_wait\":");
  ob_put_i64(a->tcp_time_wait);
  ob_puts(",\"zombie\":");
  ob_put_i64(a->tcp_zombie);
  ob_puts(",\"rto_backoff\":");
  ob_put_u64(a->rto_backoff_count);
  ob_puts(",\"rto_backoff_delta\":");
  ob_put_u64(d->rto_backoff_delta);
  ob_puts("}}\n");

  ob_flush();
}

static void
report(struct net_audit *a)
{
  int in_use = a->mbuf_total - a->mbuf_free;

  printf("== memaudit: kiem toan bo nho ngan xep mang ==\n");
  printf("mbuf pool : total=%d free=%d (walk=%d) in_use=%d refcnt_used=%d "
         "bad=%d min_free=%d\n",
         a->mbuf_total, a->mbuf_free, a->mbuf_free_walk, in_use,
         a->mbuf_refcnt_used, a->mbuf_bad, a->mbuf_min_free);
  printf("            alloc_fail=%d wait_sleeps=%d double_free=%d\n",
         a->mbuf_alloc_fail, a->mbuf_wait_sleeps, a->mbuf_double_free);
  printf("e1000     : rx_ring=%d tx_inflight=%d loss=%d%% tx_pkts=%d "
         "tx_loss_sim=%d tx_ring_full=%d rx_pkts=%d rx_nombuf=%d\n",
         a->rx_ring_held, a->tx_inflight, a->loss_rate, a->tx_packets,
         a->tx_loss_sim, a->tx_ring_full, a->rx_packets, a->rx_nombuf);
  printf("arp       : valid=%d pending_entries=%d pending_mbufs=%d\n",
         a->arp_valid, a->arp_pending_entries, a->arp_pending_mbufs);
  printf("tcp       : pcb_free=%d/%d listen=%d conns=%d time_wait=%d "
         "zombie=%d rtx_mbufs=%d ooo_mbufs=%d\n",
         a->tcp_pcb_free, a->tcp_pcb_total, a->tcp_listen, a->tcp_conns,
         a->tcp_time_wait, a->tcp_zombie, a->tcp_rtx_mbufs, a->tcp_ooo_mbufs);
  printf("doi chieu : free(%d) + rx_ring(%d) + tx(%d) + arp(%d) + rtx(%d) + "
         "ooo(%d) = %d/%d\n",
         a->mbuf_free, a->rx_ring_held, a->tx_inflight, a->arp_pending_mbufs,
         a->tcp_rtx_mbufs, a->tcp_ooo_mbufs, a->accounted, a->mbuf_total);
  printf("telemetry : ts_ms=%lu tx_bytes=%lu rx_bytes=%lu rx_peak=%d/32 "
         "tx_peak=%d/32 arp_res=%u arp_miss=%u rto_backoff=%u\n",
         (uint64)(a->ts_us / 1000UL), a->tx_bytes, a->rx_bytes, a->rx_ring_peak,
         a->tx_inflight_max, a->arp_resolve_count, a->arp_miss_count,
         a->rto_backoff_count);
}

// kiem tra cac dieu kien zero-leak, in tung loi. tra ve so loi.
static int
verdict(struct net_audit *a, int silent)
{
  int fail = 0;

  if (a->leaked != 0) {
    if (!silent)
      printf("  LOI: leaked=%d mbuf khong thuoc noi nao\n", a->leaked);
    fail++;
  }
  if (a->mbuf_free_walk != a->mbuf_free) {
    if (!silent)
      printf("  LOI: free_list dai %d != mbuf_free_count %d\n",
             a->mbuf_free_walk, a->mbuf_free);
    fail++;
  }
  if (a->mbuf_refcnt_used != a->mbuf_total - a->mbuf_free) {
    if (!silent)
      printf("  LOI: refcnt_used %d != total - free %d\n", a->mbuf_refcnt_used,
             a->mbuf_total - a->mbuf_free);
    fail++;
  }
  if (a->mbuf_bad != 0 || a->mbuf_double_free != 0) {
    if (!silent)
      printf("  LOI: mbuf hong ref_cnt=%d double_free=%d\n", a->mbuf_bad,
             a->mbuf_double_free);
    fail++;
  }
  if (a->tcp_zombie != 0) {
    if (!silent)
      printf("  LOI: %d pcb zombie (CLOSED, mo coi, khong duoc thu hoi)\n",
             a->tcp_zombie);
    fail++;
  }
  return fail;
}

static void
usage(void)
{
  printf("usage: memaudit [-f] [-j] [-k] [-q sec] [-w [sec] | -w [-j] [-n frames] [-i ticks] [-C]] [-W [frames]]\n");
  exit(1);
}

int
main(int argc, char *argv[])
{
  int flags = 0;
  int wait_sec = 0;
  int watch_mode = 0;
  int json_mode = 0;
  int do_clear = 1;
  int max_frames = WATCH_DEF_FRAMES;
  int interval_ticks = WATCH_DEF_TICKS;
  int kernel_dump = 0;
  struct net_audit a, prev;
  struct delta_stats d;

  for (int i = 1; i < argc; i++) {
    if (strcmp(argv[i], "-f") == 0) {
      flags |= NETAUDIT_FLUSH_ARP;
    } else if (strcmp(argv[i], "-k") == 0) {
      kernel_dump = 1;
    } else if (strcmp(argv[i], "-j") == 0) {
      json_mode = 1;
    } else if (strcmp(argv[i], "-C") == 0) {
      do_clear = 0;
    } else if (strcmp(argv[i], "-n") == 0 && i + 1 < argc && is_uint_str(argv[i + 1])) {
      max_frames = atoi(argv[++i]);
    } else if (strcmp(argv[i], "-i") == 0 && i + 1 < argc && is_uint_str(argv[i + 1])) {
      interval_ticks = atoi(argv[++i]);
      if (interval_ticks < 1)
        interval_ticks = 1;
    } else if (strcmp(argv[i], "-q") == 0 && i + 1 < argc && is_uint_str(argv[i + 1])) {
      wait_sec = atoi(argv[++i]);
    } else if (strcmp(argv[i], "-W") == 0) {
      watch_mode = 1;
      if (i + 1 < argc && is_uint_str(argv[i + 1]))
        max_frames = atoi(argv[++i]);
    } else if (strcmp(argv[i], "-w") == 0) {
      // tuong thich tuan 6: `memaudit -w <so_giay>` la cho ve trang thai nghi.
      // tuan 7: `memaudit -w` (khong co so phia sau) la che do watch truc quan.
      if (i + 1 < argc && is_uint_str(argv[i + 1])) {
        wait_sec = atoi(argv[++i]);
      } else {
        watch_mode = 1;
      }
    } else {
      usage();
    }
  }

  if (kernel_dump) {
    memaudit(0, flags);
    exit(0);
  }

  // Che do giam sat truc quan thoi gian thuc (Tuan 7: -w / -W)
  if (watch_mode) {
    int has_prev = 0;
    int frame = 0;
    memset(&prev, 0, sizeof(prev));

    while (max_frames == 0 || frame < max_frames) {
      int is_last = (max_frames > 0 && frame + 1 == max_frames);
      int req_flags = is_last ? flags : NETAUDIT_FAST;

      memset(&a, 0, sizeof(a));
      if (memaudit(&a, req_flags) < 0 && a.mbuf_total == 0) {
        printf("memaudit: syscall that bai\n");
        exit(1);
      }

      compute_delta(&a, &prev, has_prev, &d);
      frame++;

      if (json_mode)
        render_json(&a, &d);
      else
        render_watch_ansi(&a, &d, frame, do_clear);

      prev = a;
      has_prev = 1;

      if (max_frames > 0 && frame >= max_frames)
        break;
      pause(interval_ticks);
    }
    exit(0);
  }

  // Che do kiem toan 1 lan hoac cho ve trang thai nghi (Tuan 6 + -j Tuan 7)
  memset(&a, 0, sizeof(a));
  if (memaudit(&a, 0) < 0 && a.mbuf_total == 0) {
    printf("memaudit: syscall that bai\n");
    exit(1);
  }

  // cho ngan xep xa het segment dang bay / ket noi dang dong
  int waited = 0;
  while (wait_sec > 0 && !quiescent(&a) && waited < wait_sec * 10) {
    pause(WAIT_POLL_TICKS);
    waited += WAIT_POLL_TICKS;
    memaudit(&a, 0);
  }
  if (wait_sec > 0 && !json_mode)
    printf("memaudit: cho %d ms de ngan xep ve trang thai nghi (%s)\n",
           waited * 100, quiescent(&a) ? "nghi" : "van con hoat dong");

  // bien ban chot (co the kem xoa bang arp)
  if (flags)
    memaudit(&a, flags);

  if (json_mode) {
    memset(&d, 0, sizeof(d));
    render_json(&a, &d);
    int fail = verdict(&a, 1);
    int restored = (a.mbuf_free + a.rx_ring_held == a.mbuf_total);
    if (quiescent(&a) && !restored)
      fail++;
    exit(fail == 0 ? 0 : 1);
  }

  report(&a);
  int fail = verdict(&a, 0);

  // pool hoi phuc 100%: moi mbuf khong nam tren rx ring deu da ve free_list
  int restored = (a.mbuf_free + a.rx_ring_held == a.mbuf_total);
  if (quiescent(&a))
    printf("hoi phuc  : free + rx_ring = %d/%d -> %s\n",
           a.mbuf_free + a.rx_ring_held, a.mbuf_total,
           restored ? "100% (nguyen ven)" : "THIEU");
  if (quiescent(&a) && !restored)
    fail++;

  if (fail == 0)
    printf("memaudit: PASS leaked=0 zombie=0 (zero memory leak)\n");
  else
    printf("memaudit: FAIL leaked=%d zombie=%d loi=%d\n", a.leaked,
           a.tcp_zombie, fail);
  exit(fail == 0 ? 0 : 1);
}
