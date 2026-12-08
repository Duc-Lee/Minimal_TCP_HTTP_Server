// cong cu tcptrace: dashboard TUI giam sat TCP thoi gian thuc tren console xv6
// bo sung ma mau ANSI theo trang thai FSM / pha BBR va sparkline cwnd 20 mau

#include "kernel/types.h"
#include "user/user.h"

#define MAX_ENTRIES    32
#define SPARK_SAMPLES  20
#define BAR_WIDTH      28
#define OUT_CAP        3584

#define C_RESET   "\033[0m"
#define C_BOLD    "\033[1m"
#define C_RED     "\033[31m"
#define C_GREEN   "\033[32m"
#define C_YELLOW  "\033[33m"
#define C_CYAN    "\033[36m"
#define C_GRAY    "\033[90m"

static const char *st_names[] = {
  "CLOSED", "LISTEN", "SYN_SENT", "SYN_RCVD", "ESTABLISHED",
  "FIN_WAIT_1", "FIN_WAIT_2", "CLOSE_WAIT", "CLOSING", "LAST_ACK", "TIME_WAIT"
};

static const char *bbr_phases[] = {
  "STARTUP", "DRAIN", "PROBE_BW", "PROBE_RTT"
};

static const char *ev_tags[] = {
  "INIT", "SLOW_START", "CONG_AVOID", "FAST_RETX", "PARTIAL_ACK",
  "RECOV_EXIT", "TIMEOUT", "STARTUP", "DRAIN", "PROBE_BW", "PROBE_RTT"
};

static const char *ev_json_names[] = {
  "INIT", "SLOW_START", "CONG_AVOID", "FAST_RETX", "PARTIAL_ACK",
  "RECOVERY_EXIT", "TIMEOUT", "BBR_STARTUP", "BBR_DRAIN",
  "BBR_PROBE_BW", "BBR_PROBE_RTT"
};

static const char *cc_name_str(int algo)
{
  if (algo == CC_BBR)
    return "BBR";
  if (algo == CC_BASIC)
    return "BASIC";
  return "RENO";
}

static const char *spark_glyphs[] = {
  "\xe2\x96\x81", "\xe2\x96\x82", "\xe2\x96\x83", "\xe2\x96\x84",
  "\xe2\x96\x85", "\xe2\x96\x86", "\xe2\x96\x87", "\xe2\x96\x88"
};

// dat buffer lon o BSS tranh tran stack 4KB cua xv6
static struct tcp_stat       st_buf[MAX_ENTRIES];
static struct tcp_event      ev_buf[TCP_EVENT_RING_SIZE];
static struct net_audit      audit_buf;
static struct tcp_fsm_counts fsm_buf;
static char                  out_buf[OUT_CAP];
static int                   out_len = 0;
static int                   plain_mode = 0;

static void ob_flush(void)
{
  if (out_len > 0) {
    write(1, out_buf, out_len);
    out_len = 0;
  }
}

static void ob_putc(char c)
{
  if (out_len >= OUT_CAP)
    ob_flush();
  out_buf[out_len++] = c;
}

static void ob_puts(const char *s)
{
  while (*s)
    ob_putc(*s++);
}

static void ob_color(const char *ansi)
{
  if (!plain_mode && ansi)
    ob_puts(ansi);
}

static void ob_u64(uint64 v)
{
  char tmp[24];
  int i = 0;
  if (v == 0) {
    ob_putc('0');
    return;
  }
  while (v > 0 && i < 23) {
    tmp[i++] = '0' + (char)(v % 10);
    v /= 10;
  }
  while (i > 0)
    ob_putc(tmp[--i]);
}

static void ob_u32(uint32 v)
{
  char tmp[16];
  int i = 0;
  if (v == 0) {
    ob_putc('0');
    return;
  }
  while (v > 0 && i < 15) {
    tmp[i++] = '0' + (v % 10);
    v /= 10;
  }
  while (i > 0)
    ob_putc(tmp[--i]);
}

static void ob_i32(int v)
{
  if (v < 0) {
    ob_putc('-');
    ob_u32((uint32)(-v));
  } else {
    ob_u32((uint32)v);
  }
}

static void ob_ip(uint32 ip)
{
  ob_u32((ip >> 24) & 0xff);
  ob_putc('.');
  ob_u32((ip >> 16) & 0xff);
  ob_putc('.');
  ob_u32((ip >> 8) & 0xff);
  ob_putc('.');
  ob_u32(ip & 0xff);
}

static const char *state_color(int st)
{
  if (st == 4) // ESTABLISHED
    return C_GREEN;
  if (st == 10 || st == 2 || st == 3) // TIME_WAIT, SYN_SENT, SYN_RCVD
    return C_YELLOW;
  if (st == 1 || st == 5 || st == 6 || st == 7 || st == 8 || st == 9)
    return C_CYAN;
  return C_GRAY;
}

static const char *bbr_color(int phase)
{
  if (phase == BBR_STARTUP)
    return C_GREEN;
  if (phase == BBR_DRAIN || phase == BBR_PROBE_RTT)
    return C_YELLOW;
  if (phase == BBR_PROBE_BW)
    return C_CYAN;
  return C_RESET;
}

static const char *ev_color(int ev)
{
  if (ev == TCP_EV_FAST_RETX || ev == TCP_EV_TIMEOUT)
    return C_RED;
  if (ev == TCP_EV_BBR_STARTUP || ev == TCP_EV_CONG_AVOID || ev == TCP_EV_RECOVERY_EXIT)
    return C_GREEN;
  if (ev == TCP_EV_BBR_DRAIN || ev == TCP_EV_BBR_PROBE_RTT || ev == TCP_EV_PARTIAL_ACK)
    return C_YELLOW;
  if (ev == TCP_EV_BBR_PROBE_BW || ev == TCP_EV_SLOW_START)
    return C_CYAN;
  return C_RESET;
}

static void draw_bar(const char *name, uint32 val, uint32 max_val, int width,
                     const char *unit, const char *color)
{
  ob_puts(name);
  ob_puts(" [");
  uint32 filled = 0;
  if (max_val > 0) {
    // tranh tran 32-bit khi cwnd lon
    filled = (uint32)(((uint64)val * (uint64)width) / (uint64)max_val);
  }
  if ((int)filled > width)
    filled = (uint32)width;

  ob_color(color);
  for (int i = 0; i < (int)filled; i++)
    ob_putc(plain_mode ? '#' : '=');
  ob_color(C_GRAY);
  for (int i = (int)filled; i < width; i++)
    ob_putc('.');
  ob_color(C_RESET);
  ob_puts("] ");
  ob_u32(val);
  ob_putc(' ');
  ob_puts(unit);
  ob_putc('\n');
}

static void draw_sparkline(int nev)
{
  ob_puts("cwnd spark (");
  ob_i32(nev);
  ob_puts(" mau): ");

  if (nev <= 0) {
    ob_color(C_GRAY);
    ob_puts("(chua co mau su kien cwnd)\n");
    ob_color(C_RESET);
    return;
  }

  uint32 min_c = ev_buf[0].cwnd;
  uint32 max_c = ev_buf[0].cwnd;
  for (int i = 1; i < nev; i++) {
    if (ev_buf[i].cwnd < min_c) min_c = ev_buf[i].cwnd;
    if (ev_buf[i].cwnd > max_c) max_c = ev_buf[i].cwnd;
  }
  if (max_c < 1460)
    max_c = 1460;

  ob_putc('[');
  for (int i = 0; i < nev; i++) {
    uint32 val = ev_buf[i].cwnd;
    int idx = (int)(((uint64)val * 7ULL) / (uint64)max_c);
    if (idx < 0) idx = 0;
    if (idx > 7) idx = 7;
    ob_color(ev_color(ev_buf[i].event_type));
    if (plain_mode) {
      static const char ascii_sp[] = " .:-=+*#";
      ob_putc(ascii_sp[idx]);
    } else {
      ob_puts(spark_glyphs[idx]);
    }
  }
  ob_color(C_RESET);
  ob_puts("] ");

  struct tcp_event *last = &ev_buf[nev - 1];
  const char *etag = (last->event_type <= TCP_EV_BBR_PROBE_RTT) ? ev_tags[last->event_type] : "EV";
  ob_color(ev_color(last->event_type));
  ob_puts(etag);
  ob_color(C_RESET);
  ob_puts(" now=");
  ob_u32(last->cwnd);
  ob_puts("B ss=");
  ob_u32(last->ssthresh);
  ob_puts("B range=[");
  ob_u32(min_c);
  ob_puts("..");
  ob_u32(max_c);
  ob_puts("]\n");
}

static void render_json(int max_ev)
{
  if (max_ev <= 0 || max_ev > TCP_EVENT_RING_SIZE)
    max_ev = TCP_EVENT_RING_SIZE;

  int nev = tcpevents(ev_buf, max_ev, &fsm_buf);
  if (nev < 0)
    nev = 0;

  int cc_algo = get_cc();
  int loss = get_loss_rate();

  ob_puts("{\"cc_name\":\"");
  ob_puts(cc_name_str(cc_algo));
  ob_puts("\",\"loss_rate\":");
  ob_i32(loss);
  ob_puts(",\"total_events\":");
  ob_u32(fsm_buf.total_events);
  ob_puts(",\"fsm\":{\"active\":");
  ob_u32(fsm_buf.total_active);
  ob_puts(",\"pcb_free\":");
  ob_u32(fsm_buf.pcb_free);
  ob_puts(",\"zombie\":");
  ob_u32(fsm_buf.zombie);
  ob_puts("},\"events\":[");

  for (int i = 0; i < nev; i++) {
    struct tcp_event *e = &ev_buf[i];
    const char *ev_name = (e->event_type <= TCP_EV_BBR_PROBE_RTT)
                            ? ev_json_names[e->event_type] : "UNKNOWN";
    const char *phase = (e->cc_algo == CC_BBR && e->bbr_state <= BBR_PROBE_RTT)
                          ? bbr_phases[e->bbr_state] : "NONE";
    if (i > 0)
      ob_putc(',');
    ob_puts("{\"seq\":");
    ob_u32(e->seq);
    ob_puts(",\"t_us\":");
    ob_u64(e->tick_us);
    ob_puts(",\"cc\":\"");
    ob_puts(cc_name_str(e->cc_algo));
    ob_puts("\",\"cwnd\":");
    ob_u32(e->cwnd);
    ob_puts(",\"ssthresh\":");
    ob_u32(e->ssthresh);
    ob_puts(",\"rtt_us\":");
    ob_u32(e->rtt_us);
    ob_puts(",\"min_rtt_us\":");
    ob_u32(e->min_rtt_us);
    ob_puts(",\"kbps\":");
    ob_u32(e->delivery_kbps);
    ob_puts(",\"phase\":\"");
    ob_puts(phase);
    ob_puts("\",\"ev\":\"");
    ob_puts(ev_name);
    ob_puts("\"}");
  }

  ob_puts("]}\n");
  ob_flush();
}

int main(int argc, char *argv[])
{
  int max_frames = 20; // mac dinh 20 khung (10 giay), 0 = chay vo han
  int json_mode = 0;
  int json_limit = TCP_EVENT_RING_SIZE;

  for (int a = 1; a < argc; a++) {
    if (strcmp(argv[a], "-p") == 0) {
      plain_mode = 1;
    } else if (strcmp(argv[a], "--json") == 0 || strcmp(argv[a], "-j") == 0) {
      json_mode = 1;
    } else if (strcmp(argv[a], "-n") == 0 && a + 1 < argc) {
      json_limit = atoi(argv[++a]);
    } else {
      max_frames = atoi(argv[a]);
    }
  }

  if (json_mode) {
    render_json(json_limit);
    exit(0);
  }

  int frame = 0;
  while (max_frames == 0 || frame < max_frames) {
    int n = netstat(st_buf, MAX_ENTRIES);
    if (n < 0) {
      printf("tcptrace: khong the doc thong ke netstat\n");
      exit(1);
    }

    int leaked = memaudit(&audit_buf, 0);
    int nev = tcpevents(ev_buf, SPARK_SAMPLES, &fsm_buf);
    int cc_algo = get_cc();
    int loss = get_loss_rate();

    if (!plain_mode)
      ob_puts("\033[2J\033[H");

    // dong tieu de tong quan
    ob_color(C_BOLD);
    ob_puts("[tcptrace - LIVE]");
    ob_color(C_RESET);
    ob_puts(" frame=");
    ob_i32(frame + 1);
    ob_puts(" | cc=");
    if (cc_algo == CC_BBR) {
      ob_color(C_CYAN);
      ob_puts("BBR");
    } else if (cc_algo == CC_BASIC) {
      ob_color(C_GRAY);
      ob_puts("BASIC");
    } else {
      ob_color(C_YELLOW);
      ob_puts("RENO");
    }
    ob_color(C_RESET);
    ob_puts(" | loss=");
    ob_i32(loss);
    ob_puts("% | mbuf=");
    ob_i32(audit_buf.mbuf_free);
    ob_putc('/');
    ob_i32(audit_buf.mbuf_total);
    ob_puts(" (");
    ob_color(leaked == 0 ? C_GREEN : C_RED);
    ob_puts("leaked=");
    ob_i32(leaked);
    ob_color(C_RESET);
    ob_puts(")\n");

    // dong tom tat 11 trang thai FSM & PCB
    ob_puts("fsm: ");
    ob_color(C_CYAN);
    ob_puts("LISTEN=");
    ob_u32(fsm_buf.counts[1]);
    ob_color(C_YELLOW);
    ob_puts(" SYN_R=");
    ob_u32(fsm_buf.counts[3]);
    ob_color(C_GREEN);
    ob_puts(" ESTAB=");
    ob_u32(fsm_buf.counts[4]);
    ob_color(C_CYAN);
    ob_puts(" FIN=");
    ob_u32(fsm_buf.counts[5] + fsm_buf.counts[6] + fsm_buf.counts[7] + fsm_buf.counts[8] + fsm_buf.counts[9]);
    ob_color(C_YELLOW);
    ob_puts(" TW=");
    ob_u32(fsm_buf.counts[10]);
    ob_color(C_RESET);
    ob_puts(" | free=");
    ob_u32(fsm_buf.pcb_free);
    ob_puts(" ");
    ob_color(fsm_buf.zombie == 0 ? C_GREEN : C_RED);
    ob_puts("zombie=");
    ob_u32(fsm_buf.zombie);
    ob_color(C_RESET);
    ob_puts(" ev=");
    ob_u32(fsm_buf.total_events);
    ob_putc('\n');

    // sparkline cwnd 20 mau gan nhat
    draw_sparkline(nev);
    ob_putc('\n');

    int active_conns = 0;
    for (int i = 0; i < n; i++) {
      if (st_buf[i].state == 0)
        continue;

      const char *sname = (st_buf[i].state >= 0 && st_buf[i].state <= 10)
                            ? st_names[st_buf[i].state] : "UNKNOWN";

      ob_puts("conn ");
      ob_i32(i + 1);
      ob_puts(": ");
      ob_ip(st_buf[i].local_ip);
      ob_putc(':');
      ob_u32(st_buf[i].local_port);
      ob_puts(" -> ");
      ob_ip(st_buf[i].remote_ip);
      ob_putc(':');
      ob_u32(st_buf[i].remote_port);
      ob_puts(" [");
      ob_color(state_color(st_buf[i].state));
      ob_puts(sname);
      ob_color(C_RESET);
      ob_puts("]\n");

      // chi tiet ket noi dang truyen tai du lieu
      if (st_buf[i].state == 4 || st_buf[i].state == 7 || st_buf[i].state == 5 || st_buf[i].state == 6) {
        active_conns++;

        ob_puts("  cc: ");
        if (st_buf[i].cc_algo == CC_BBR) {
          const char *phase = (st_buf[i].bbr_state >= 0 && st_buf[i].bbr_state <= 3)
                                ? bbr_phases[st_buf[i].bbr_state] : "BBR";
          ob_puts("BBR (");
          ob_color(bbr_color(st_buf[i].bbr_state));
          ob_puts(phase);
          ob_color(C_RESET);
          ob_puts(") | bw=");
          ob_u32(st_buf[i].max_bw / 1024);
          ob_puts(" KB/s | bdp=");
          ob_u32(st_buf[i].bdp);
          ob_puts(" B\n");
        } else if (st_buf[i].cc_algo == CC_BASIC) {
          ob_puts("Basic (Fixed Window)\n");
        } else {
          ob_color(C_YELLOW);
          ob_puts("Reno");
          ob_color(C_RESET);
          ob_putc('\n');
        }

        ob_puts("  rtt=");
        ob_u32(st_buf[i].rtt_us);
        ob_puts(" us | min_rtt=");
        ob_u32(st_buf[i].min_rtt_us);
        ob_puts(" us | rate=");
        ob_u32(st_buf[i].delivery_rate / 1024);
        ob_puts(" KB/s\n");

        uint32 in_flight = (st_buf[i].snd_nxt >= st_buf[i].snd_una)
                             ? (st_buf[i].snd_nxt - st_buf[i].snd_una) : 0;
        ob_puts("  inflight=");
        ob_u32(in_flight);
        ob_puts(" B | dupack=");
        ob_u32(st_buf[i].dupack_cnt);
        ob_puts(" | backoff=");
        if (st_buf[i].backoff > 0)
          ob_color(C_RED);
        ob_i32(st_buf[i].backoff);
        ob_color(C_RESET);
        ob_putc('\n');

        uint32 scale_max = 65535;
        if (st_buf[i].cwnd > scale_max || st_buf[i].ssthresh > scale_max)
          scale_max = 262140;

        draw_bar("  cwnd    ", st_buf[i].cwnd, scale_max, BAR_WIDTH, "B", C_GREEN);
        draw_bar("  ssthresh", st_buf[i].ssthresh, scale_max, BAR_WIDTH, "B", C_YELLOW);
        draw_bar("  rto     ", st_buf[i].rto, 3000, BAR_WIDTH, "ms", st_buf[i].backoff > 0 ? C_RED : C_CYAN);
        ob_putc('\n');
      }
    }

    if (active_conns == 0) {
      ob_color(C_GRAY);
      ob_puts("  khong co ket noi truyen du lieu nao dang active\n\n");
      ob_color(C_RESET);
    }

    ob_flush();
    frame++;
    if (max_frames == 0 || frame < max_frames)
      pause(5); // ngu 500ms giua cac lan refresh
  }

  exit(0);
}
