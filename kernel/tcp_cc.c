// kiem soat tac nghen tcp (RFC 5681 - TCP Reno & Google BBR - tuan 5 TV2)

#include "types.h"
#include "riscv.h"
#include "defs.h"
#include "param.h"
#include "spinlock.h"
#include "net.h"

// Gioi han cwnd toi da de tranh tran mbuf pool trong xv6 (512 mbufs tong cong)
#define MAX_CWND (32 * TCP_MSS)

// Thuat toan mac dinh he thong: BBR (co the doi bang syscall sys_set_cc)
int tcp_cc_algo = CC_BBR;

// Ring buffer su kien cwnd trong kernel (tuan 7 - TV2)
// Quy tac khoa: tcp_ev_ring.lock la leaf lock (khong bao gio acquire lock khac
// hoac goi kalloc/printk/either_copyout khi dang giu khoa nay).
static struct {
  struct spinlock lock;
  int initialized;
  struct tcp_event entries[TCP_EVENT_RING_SIZE];
  uint32 head;     // vi tri ghi tiep theo (0..TCP_EVENT_RING_SIZE-1)
  uint32 count;    // so su kien hop le trong ring (<= TCP_EVENT_RING_SIZE)
  uint32 next_seq; // bo dem thu tu su kien don dieu (>= 1)
} tcp_ev_ring;

static const struct {
  const char *name;
  uint8 code;
} tcp_ev_map[] = {
  { "INIT",                 TCP_EV_INIT },
  { "SLOW_START",           TCP_EV_SLOW_START },
  { "CONGESTION_AVOIDANCE", TCP_EV_CONG_AVOID },
  { "FAST_RETRANSMIT",      TCP_EV_FAST_RETX },
  { "PARTIAL_ACK",          TCP_EV_PARTIAL_ACK },
  { "RECOVERY_EXIT",        TCP_EV_RECOVERY_EXIT },
  { "TIMEOUT",              TCP_EV_TIMEOUT },
  { "BASIC_TIMEOUT",        TCP_EV_TIMEOUT },
  { "BBR_STARTUP",          TCP_EV_BBR_STARTUP },
  { "BBR_DRAIN",            TCP_EV_BBR_DRAIN },
  { "BBR_PROBE_BW",         TCP_EV_BBR_PROBE_BW },
  { "BBR_PROBE_RTT",        TCP_EV_BBR_PROBE_RTT },
  { "BBR_FAST_RETX",        TCP_EV_FAST_RETX },
  { "BBR_TIMEOUT",          TCP_EV_TIMEOUT },
};

static uint8
tcp_ev_code(const char *ev)
{
  for (int i = 0; i < (int)(sizeof(tcp_ev_map) / sizeof(tcp_ev_map[0])); i++) {
    if (strncmp(ev, tcp_ev_map[i].name, 32) == 0)
      return tcp_ev_map[i].code;
  }
  return TCP_EV_INIT;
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

void
tcp_cc_event_init(void)
{
  if (!tcp_ev_ring.initialized) {
    initlock(&tcp_ev_ring.lock, "tcp_ev_ring");
    tcp_ev_ring.initialized = 1;
  }
  acquire(&tcp_ev_ring.lock);
  tcp_ev_ring.head = 0;
  tcp_ev_ring.count = 0;
  tcp_ev_ring.next_seq = 1;
  release(&tcp_ev_ring.lock);
}

static void
tcp_cc_record_raw(uint64 tick_us, uint16 lport, uint16 rport, uint8 cc_algo,
                  uint8 bbr_state, uint8 ev_code, uint32 cwnd, uint32 ssthresh,
                  uint32 rtt_us, uint32 min_rtt_us, uint32 delivery_kbps)
{
  if (!tcp_ev_ring.initialized)
    return;

  acquire(&tcp_ev_ring.lock);
  struct tcp_event *e = &tcp_ev_ring.entries[tcp_ev_ring.head];
  e->tick_us = tick_us;
  e->seq = tcp_ev_ring.next_seq++;
  e->cwnd = cwnd;
  e->ssthresh = ssthresh;
  e->rtt_us = rtt_us;
  e->delivery_kbps = delivery_kbps;
  e->local_port = lport;
  e->remote_port = rport;
  e->cc_algo = cc_algo;
  e->bbr_state = bbr_state;
  e->event_type = ev_code;
  e->pad = 0;
  e->min_rtt_us = min_rtt_us;

  tcp_ev_ring.head = (tcp_ev_ring.head + 1) % TCP_EVENT_RING_SIZE;
  if (tcp_ev_ring.count < TCP_EVENT_RING_SIZE)
    tcp_ev_ring.count++;
  release(&tcp_ev_ring.lock);
}

// Ghi su kien vao ring buffer kernel va in log UART cho host plotter
static inline void
tcp_cc_trace(struct tcp_pcb *pcb, const char *ev)
{
  uint64 now_us = tcp_now_us();
  uint32 kbps = pcb->delivery_rate / 1024;
  uint8 ev_code = tcp_ev_code(ev);

  tcp_cc_record_raw(now_us, pcb->local_port, pcb->remote_port,
                    (uint8)pcb->cc_algo, (uint8)pcb->bbr_state, ev_code,
                    pcb->cwnd, pcb->ssthresh, pcb->latest_rtt_us,
                    pcb->min_rtt_us, kbps);

  printk("cwnd: t=%d %s cwnd=%d ssthresh=%d rtt_us=%u kbps=%u phase=%d t_us=%lu\n",
         ticks, ev, pcb->cwnd, pcb->ssthresh, pcb->latest_rtt_us, kbps,
         pcb->bbr_state, now_us);
}

// Chuyen doi thuat toan kiem soat tac nghen toan cuc va cac PCB dang hoat dong
int
tcp_set_cc_algo(int algo)
{
  if (algo != CC_RENO && algo != CC_BBR && algo != CC_BASIC)
    return -1;
  int old = tcp_cc_algo;
  tcp_cc_algo = algo;
  tcp_pcb_update_cc(algo);
  return old;
}

// Lay thuat toan kiem soat tac nghen hien tai
int
tcp_get_cc_algo(void)
{
  return tcp_cc_algo;
}

// Khoi tao cac thong so BBR cho PCB
static void
bbr_init(struct tcp_pcb *pcb)
{
  pcb->bbr_state = BBR_STARTUP;
  pcb->bbr_max_bw = 10000000; // Uoc luong khoi diem 10 MB/s (~80 Mbps tren QEMU)
  pcb->bbr_bdp = 16 * TCP_MSS;
  pcb->bbr_target_cwnd = 16 * TCP_MSS;
  pcb->bbr_cycle_idx = 0;
  pcb->bbr_cycle_stamp = tcp_now_us();
  pcb->bbr_rtt_stamp = 0;
  pcb->bbr_round_delivered = 0;
  pcb->bbr_round_count = 0;
  pcb->bbr_bw_plateau_cnt = 0;
  pcb->bbr_prev_max_bw = 0;
}

// Khoi tao cac thong so kiem soat tac nghen cho PCB
void
tcp_cc_init(struct tcp_pcb *pcb)
{
  pcb->cc_algo = tcp_cc_algo;
  pcb->cwnd = 16 * TCP_MSS;      // Initial window (22.4 KB)
  pcb->ssthresh = 65535;         // Slow start threshold ban dau
  pcb->dupack_cnt = 0;
  pcb->recover = pcb->iss;
  bbr_init(pcb);
  tcp_cc_trace(pcb, "INIT");
}

// Truyen lai nhanh segment dau hang doi retransmit_q
void
tcp_fast_retransmit(struct tcp_pcb *pcb)
{
  if (!pcb->retransmit_q)
    return;

  struct mbuf *m = pcb->retransmit_q;
  m->retransmitted = 1; // Quy tac Karn: khong lay mau RTT tu goi truyen lai

  struct mbuf *copy = mbufalloc(MBUF_DEFAULT_HEAD);
  if (copy) {
    char *dst = mbufput(copy, m->len);
    if (dst) {
      memmove(dst, m->head, m->len);
      ip_output(copy, pcb->remote_ip, IP_PROTO_TCP);
    } else {
      mbuffree(copy);
    }
  }

  uint32 t = pcb->rto / 100;
  pcb->rto_deadline = ticks + (t ? t : 1);
}

// Xu ly ACK cho thuat toan Reno / NewReno (RFC 5681, RFC 6582)
static void
reno_on_ack(struct tcp_pcb *pcb, uint32 ack)
{
  uint32 old_cwnd = pcb->cwnd;

  if (pcb->dupack_cnt >= 3) {
    if ((int32)(ack - pcb->recover) < 0) {
      // RFC 6582 (NewReno): Partial ACK!
      // Van con goi tin khac bi mat trong cung mot cua so truyen
      // Truyen lai ngay lap tuc goi tiep theo bi thieu ma KHONG can cho RTO timeout (200ms)!
      tcp_fast_retransmit(pcb);
      // Giu nguyen Fast Recovery va dat lai deadline RTO
      pcb->cwnd = pcb->ssthresh + 3 * TCP_MSS;
      uint32 t = pcb->rto / 100;
      pcb->rto_deadline = ticks + (t ? t : 1);
      tcp_cc_trace(pcb, "PARTIAL_ACK");
      wakeup(pcb);
      return;
    } else {
      // Full ACK: Toan bo du lieu gui truoc khi vao Fast Recovery da duoc ACK
      // Thoat Fast Recovery, deflate cua so ve ssthresh
      pcb->cwnd = pcb->ssthresh;
      pcb->dupack_cnt = 0;
      pcb->recover = ack;
      tcp_cc_trace(pcb, "RECOVERY_EXIT");
    }
  } else {
    pcb->dupack_cnt = 0;
    // Sau RTO timeout trong cua so co nhieu goi bi mat (loss 20-50%):
    // Neu ACK moi van chua vuot qua moc recover (snd_nxt luc timeout) va
    // van con segment cu trong retransmit_q, truyen lai ngay segment dau
    // hang doi thay vi doi them 200ms cho moi lo hong trong cung cua so.
    if ((int32)(ack - pcb->recover) < 0 && pcb->retransmit_q) {
      tcp_fast_retransmit(pcb);
    } else {
      pcb->recover = ack;
    }
  }

  if (pcb->cwnd < pcb->ssthresh) {
    // Slow Start: tang 1 MSS cho moi ACK xac nhan du lieu moi
    pcb->cwnd += TCP_MSS;
  } else {
    // Congestion Avoidance: tang MSS * MSS / cwnd cho moi ACK (AIMD)
    uint32 inc = (TCP_MSS * TCP_MSS) / pcb->cwnd;
    if (inc == 0)
      inc = 1;
    pcb->cwnd += inc;
  }

  if (pcb->cwnd > MAX_CWND)
    pcb->cwnd = MAX_CWND;

  if ((pcb->cwnd / TCP_MSS) != (old_cwnd / TCP_MSS)) {
    tcp_cc_trace(pcb, (pcb->cwnd < pcb->ssthresh) ? "SLOW_START" : "CONGESTION_AVOIDANCE");
  }
}

// Xu ly ACK cho thuat toan Google BBR
static void
bbr_on_ack(struct tcp_pcb *pcb, uint32 ack)
{
  uint32 old_cwnd = pcb->cwnd;

  // 1. Reset duplicate ack count khi nhan ACK moi tien bo
  // Neu van con lo hong tiep theo trong cung cua so [ack, recover) (Partial ACK
  // khi mat nhieu goi o muc loss 20-50%), truyen lai ngay segment dau hang doi
  pcb->dupack_cnt = 0;
  if ((int32)(ack - pcb->recover) < 0 && pcb->retransmit_q) {
    tcp_fast_retransmit(pcb);
  } else {
    pcb->recover = ack;
  }

  // 2. Cap nhat bo loc max_bw (uoc luong toc do truyen cuc dai)
  if (pcb->delivery_rate > pcb->bbr_max_bw) {
    pcb->bbr_max_bw = pcb->delivery_rate;
  }

  // 3. Tinh toan BDP = max_bw * min_rtt
  // Lay min_rtt tu cua so 10 giay do TV1 cung cap (hoac fallback sang latest_rtt_us)
  uint32 min_rtt = pcb->min_rtt_us;
  if (min_rtt == 0)
    min_rtt = pcb->latest_rtt_us ? pcb->latest_rtt_us : 1000;

  uint64 bdp = ((uint64)pcb->bbr_max_bw * (uint64)min_rtt) / 1000000ULL;
  // Giu nguong san BDP toi thieu 20 MSS de tranh collapse cwnd tren QEMU SLIRP
  // (min_rtt loopback sub-ms khien BDP tho tut xuong 4 MSS va khoa PROBE_BW o 16 MSS),
  // giu cua so PROBE_BW dao dong an toan trong 19..29 MSS (< TX_RING_SIZE=32).
  if (bdp < 20 * TCP_MSS)
    bdp = 20 * TCP_MSS;
  pcb->bbr_bdp = (uint32)bdp;

  // 4. Theo doi cac vong round-trip
  if (pcb->delivered >= pcb->bbr_round_delivered) {
    pcb->bbr_round_count++;
    pcb->bbr_round_delivered = pcb->delivered + pcb->bbr_bdp;

    // Trong pha STARTUP: theo doi bbr_bw_plateau_cnt de phat hien day ong truyen
    if (pcb->bbr_state == BBR_STARTUP) {
      if (pcb->bbr_max_bw < (pcb->bbr_prev_max_bw * 5) / 4) {
        pcb->bbr_bw_plateau_cnt++;
      } else {
        pcb->bbr_bw_plateau_cnt = 0;
        pcb->bbr_prev_max_bw = pcb->bbr_max_bw;
      }
    }
  }

  // 5. May trang thai 4 pha Google BBR
  uint64 now = tcp_now_us();
  // Bang pacing gains cho 8 pha chu ky trong PROBE_BW (chia cho 8: 1.25, 0.75, 1.0, ...)
  static const uint32 bbr_pacing_gains[8] = { 10, 6, 8, 8, 8, 8, 8, 8 };

  switch (pcb->bbr_state) {
  case BBR_STARTUP:
    // Tang toc nhanh: moi ACK tang 1 MSS de nhanh chong lap day ong dan
    pcb->cwnd += TCP_MSS;
    // Neu bang thong dung lai (plateau >= 3 rounds) hoac cwnd dat nguong toi da
    if (pcb->bbr_bw_plateau_cnt >= 3 || pcb->cwnd >= MAX_CWND) {
      pcb->bbr_state = BBR_DRAIN;
      tcp_cc_trace(pcb, "BBR_DRAIN");
    }
    break;

  case BBR_DRAIN:
    // Xa hang doi da tich luy trong STARTUP ve lai BDP
    if (pcb->cwnd > pcb->bbr_bdp + 2 * TCP_MSS) {
      pcb->cwnd = pcb->bbr_bdp + 2 * TCP_MSS;
    }
    // Khi du lieu in-flight giam xuong <= BDP thi sang PROBE_BW
    uint32 in_flight = pcb->snd_nxt - pcb->snd_una;
    if (in_flight <= pcb->bbr_bdp || pcb->delivered >= pcb->bbr_round_delivered) {
      pcb->bbr_state = BBR_PROBE_BW;
      pcb->bbr_cycle_idx = 0;
      pcb->bbr_cycle_stamp = now;
      tcp_cc_trace(pcb, "BBR_PROBE_BW");
    }
    break;

  case BBR_PROBE_BW:
    // Kiem tra bo loc min_rtt 10s co bi het han khong (-> BBR_PROBE_RTT)
    if (pcb->min_rtt_expired) {
      pcb->bbr_state = BBR_PROBE_RTT;
      pcb->bbr_rtt_stamp = now;
      pcb->cwnd = 4 * TCP_MSS;
      tcp_cc_trace(pcb, "BBR_PROBE_RTT");
      break;
    }

    // Chuyen pha chu ky sau moi RTT (toi thieu 20ms)
    uint32 rtt_interval = min_rtt > 20000 ? min_rtt : 20000;
    if (now - pcb->bbr_cycle_stamp >= rtt_interval) {
      pcb->bbr_cycle_idx = (pcb->bbr_cycle_idx + 1) % 8;
      pcb->bbr_cycle_stamp = now;
    }

    // Dieu chinh cwnd theo gain cua pha chu ky hien tai; giu vung cua so khi dang recovery
    uint32 gain = bbr_pacing_gains[pcb->bbr_cycle_idx];
    uint32 target = (pcb->bbr_bdp * gain) / 8 + 4 * TCP_MSS;
    if (pcb->cwnd < target) {
      pcb->cwnd += TCP_MSS;
    } else if ((int32)(ack - pcb->recover) >= 0 &&
               pcb->cwnd > target && pcb->cwnd > 16 * TCP_MSS) {
      pcb->cwnd -= TCP_MSS / 2;
    }
    break;

  case BBR_PROBE_RTT:
    // Thu hep cua so ve 4 MSS trong 200 ms de xa bo dem mang va do chinh xac min_rtt
    pcb->cwnd = 4 * TCP_MSS;
    if (now - pcb->bbr_rtt_stamp >= 200000ULL) {
      pcb->min_rtt_expired = 0;
      pcb->min_rtt_stamp_us = now;
      pcb->bbr_state = BBR_PROBE_BW;
      pcb->bbr_cycle_idx = 0;
      pcb->bbr_cycle_stamp = now;
      pcb->cwnd = pcb->bbr_bdp + 4 * TCP_MSS;
      tcp_cc_trace(pcb, "BBR_PROBE_BW");
    }
    break;
  }

  // Gioi han cua so phu hop voi bang thong va buffer QEMU
  if (pcb->bbr_state != BBR_PROBE_RTT && pcb->cwnd < 16 * TCP_MSS)
    pcb->cwnd = 16 * TCP_MSS;
  if (pcb->cwnd > MAX_CWND)
    pcb->cwnd = MAX_CWND;

  if ((pcb->cwnd / TCP_MSS) != (old_cwnd / TCP_MSS)) {
    const char *ev_name = (pcb->bbr_state == BBR_STARTUP) ? "BBR_STARTUP" :
                          (pcb->bbr_state == BBR_DRAIN) ? "BBR_DRAIN" :
                          (pcb->bbr_state == BBR_PROBE_BW) ? "BBR_PROBE_BW" : "BBR_PROBE_RTT";
    tcp_cc_trace(pcb, ev_name);
  }
}

// Xu ly khi nhan duoc ACK xac nhan du lieu moi (snd_una tien len)
void
tcp_cc_on_ack(struct tcp_pcb *pcb, uint32 ack)
{
  if (pcb->cc_algo == CC_BASIC) {
    // TCP co ban (Baseline truoc tuan 3): cua so co dinh 16 MSS, khong AIMD/BBR
    pcb->dupack_cnt = 0;
    pcb->cwnd = 16 * TCP_MSS;
    return;
  }
  if (pcb->cc_algo == CC_BBR)
    bbr_on_ack(pcb, ack);
  else
    reno_on_ack(pcb, ack);
}

// Xu ly khi nhan duoc Duplicate ACK (ack == snd_una)
void
tcp_cc_on_dup_ack(struct tcp_pcb *pcb, uint32 ack)
{
  pcb->dupack_cnt++;

  if (pcb->cc_algo == CC_BASIC) {
    // TCP co ban: khong ho tro Fast Retransmit / Fast Recovery, doi RTO timeout
    return;
  }

  if (pcb->cc_algo == CC_BBR) {
    // Google BBR: Mat goi KHONG phai la dau hieu tac nghen mang!
    // Khi nhan 3 Dup ACKs, lap tuc truyen lai goi bi thieu bang Fast Retransmit,
    // nhung TUYET DOI KHONG cat giam cwnd hay ssthresh, giu nguyen thong luong BDP.
    if (pcb->dupack_cnt == 3) {
      pcb->recover = pcb->snd_nxt;
      tcp_fast_retransmit(pcb);
      tcp_cc_trace(pcb, "BBR_FAST_RETX");
      wakeup(pcb);
    } else if (pcb->dupack_cnt > 3) {
      if ((pcb->dupack_cnt % 3) == 0)
        tcp_fast_retransmit(pcb);
      wakeup(pcb);
    }
    return;
  }

  // Reno / NewReno
  if (pcb->dupack_cnt == 3) {
    // Fast Retransmit (RFC 5681):
    // Tinh toan FlightSize va giam nua nguong ssthresh (Multiplicative Decrease)
    uint32 flight = pcb->snd_nxt - pcb->snd_una;
    uint32 half = flight / 2;
    if (half < 4 * TCP_MSS)
      half = 4 * TCP_MSS;
    pcb->ssthresh = half;
    pcb->cwnd = pcb->ssthresh + 3 * TCP_MSS;
    pcb->recover = pcb->snd_nxt;

    // Gui lai ngay lap tuc goi tin bi thieu dau tien
    tcp_fast_retransmit(pcb);
    tcp_cc_trace(pcb, "FAST_RETRANSMIT");
    wakeup(pcb);
  } else if (pcb->dupack_cnt > 3) {
    // Fast Recovery (RFC 5681 Window Inflation):
    pcb->cwnd += TCP_MSS;
    if (pcb->cwnd > MAX_CWND)
      pcb->cwnd = MAX_CWND;
    wakeup(pcb);
  }
}

// Xu ly khi het han bo dem thoi gian truyen lai (RTO Timeout)
void
tcp_cc_on_timeout(struct tcp_pcb *pcb)
{
  if (pcb->cc_algo == CC_BASIC) {
    pcb->cwnd = 16 * TCP_MSS;
    pcb->dupack_cnt = 0;
    tcp_cc_trace(pcb, "BASIC_TIMEOUT");
    return;
  }

  if (pcb->cc_algo == CC_BBR) {
    // Google BBR khi timeout: truyen lai goi bi thieu o dau hang doi,
    // giu nguyen bo loc bbr_max_bw va reset bbr_bw_plateau_cnt de STARTUP
    // do lai dung 3 round; chi ha sau ve 4 MSS khi mat goi lien tiep (backoff > 1).
    tcp_fast_retransmit(pcb);
    pcb->cwnd = (pcb->backoff > 1) ? (4 * TCP_MSS) : (12 * TCP_MSS);
    pcb->dupack_cnt = 0;
    pcb->recover = pcb->snd_nxt;
    pcb->bbr_state = BBR_STARTUP;
    pcb->bbr_bw_plateau_cnt = 0;
    pcb->bbr_prev_max_bw = 0;
    pcb->bbr_round_delivered = pcb->delivered + pcb->bbr_bdp;
    tcp_cc_trace(pcb, "BBR_TIMEOUT");
    return;
  }

  // Reno
  uint32 flight = pcb->snd_nxt - pcb->snd_una;
  uint32 half = flight / 2;
  if (half < 4 * TCP_MSS)
    half = 4 * TCP_MSS;
  pcb->ssthresh = half;
  pcb->cwnd = 4 * TCP_MSS;
  pcb->dupack_cnt = 0;
  pcb->recover = pcb->snd_nxt;
  tcp_cc_trace(pcb, "TIMEOUT");
}

// Lay moc seq bat dau va so luong su kien moi nhat co trong ring buffer
int
tcp_events_start_seq(int max_events, uint32 *start_seq_out)
{
  if (!tcp_ev_ring.initialized || max_events <= 0)
    return 0;

  acquire(&tcp_ev_ring.lock);
  uint32 avail = tcp_ev_ring.count;
  uint32 want = (uint32)max_events;
  if (want > avail)
    want = avail;
  if (want > 0 && start_seq_out) {
    uint32 oldest =
        (tcp_ev_ring.head + TCP_EVENT_RING_SIZE - avail) % TCP_EVENT_RING_SIZE;
    uint32 skip = avail - want;
    *start_seq_out =
        tcp_ev_ring.entries[(oldest + skip) % TCP_EVENT_RING_SIZE].seq;
  }
  release(&tcp_ev_ring.lock);
  return (int)want;
}

// Chep mot lo su kien co seq >= cur_seq (toi da batch_cap) vao bo dem kernel
int
tcp_events_copy_batch(uint32 cur_seq, struct tcp_event *out, int batch_cap)
{
  if (!tcp_ev_ring.initialized || !out || batch_cap <= 0)
    return 0;

  acquire(&tcp_ev_ring.lock);
  int copied = 0;
  if (tcp_ev_ring.count > 0) {
    uint32 oldest =
        (tcp_ev_ring.head + TCP_EVENT_RING_SIZE - tcp_ev_ring.count) %
        TCP_EVENT_RING_SIZE;
    for (uint32 i = 0; i < tcp_ev_ring.count && copied < batch_cap; i++) {
      struct tcp_event *e =
          &tcp_ev_ring.entries[(oldest + i) % TCP_EVENT_RING_SIZE];
      if (e->seq >= cur_seq)
        out[copied++] = *e;
    }
  }
  release(&tcp_ev_ring.lock);
  return copied;
}

uint32
tcp_events_total_count(void)
{
  if (!tcp_ev_ring.initialized)
    return 0;
  acquire(&tcp_ev_ring.lock);
  uint32 total = tcp_ev_ring.next_seq - 1;
  release(&tcp_ev_ring.lock);
  return total;
}

void
tcp_dump_events(void)
{
  struct tcp_event *kbuf = (struct tcp_event *)kalloc();
  if (!kbuf)
    return;

  int cap = PGSIZE / (int)sizeof(struct tcp_event);
  if (cap > 32)
    cap = 32;
  uint32 cur_seq = 0;
  int want = tcp_events_start_seq(cap, &cur_seq);
  int n = (want > 0) ? tcp_events_copy_batch(cur_seq, kbuf, want) : 0;

  printk("[tcpevents] total_recorded=%u showing=%d ring_cap=%d\n",
         tcp_events_total_count(), n, TCP_EVENT_RING_SIZE);
  for (int i = 0; i < n; i++) {
    struct tcp_event *e = &kbuf[i];
    printk("  #%u t_us=%lu cc=%d phase=%d ev=%s cwnd=%u ssth=%u rtt_us=%u kbps=%u :%d->:%d\n",
           e->seq, e->tick_us, e->cc_algo, e->bbr_state,
           tcp_ev_name(e->event_type), e->cwnd, e->ssthresh, e->rtt_us,
           e->delivery_kbps, e->local_port, e->remote_port);
  }
  kfree((void *)kbuf);
}

// Tu kiem thu ring buffer su kien & bo dem FSM (goi qua netstat -E)
int
tcp_events_selftest(void)
{
  int mbuf_before = mbuf_free_count();
  struct tcp_fsm_counts fsm;
  if (tcp_get_fsm_counts(&fsm) < 0)
    return -1;
  if (fsm.total_active + fsm.pcb_free + fsm.zombie != 32) {
    printk("tcp_events_selftest: FSM invariant mismatch active=%u free=%u zombie=%u\n",
           fsm.total_active, fsm.pcb_free, fsm.zombie);
    return -1;
  }

  // Ghi 300 su kien (> TCP_EVENT_RING_SIZE=256) de kiem tra xoay vong
  const int total_push = TCP_EVENT_RING_SIZE + 44;
  uint64 base_us = tcp_now_us();
  for (int i = 0; i < total_push; i++) {
    uint8 phase = (uint8)(i % 4);
    uint8 ev = (phase == BBR_STARTUP) ? TCP_EV_BBR_STARTUP :
               (phase == BBR_DRAIN) ? TCP_EV_BBR_DRAIN :
               (phase == BBR_PROBE_BW) ? TCP_EV_BBR_PROBE_BW : TCP_EV_BBR_PROBE_RTT;
    tcp_cc_record_raw(base_us + (uint64)i * 500ULL, 80, 50000 + (i % 8),
                      CC_BBR, phase, ev, (uint32)((16 + (i % 16)) * TCP_MSS),
                      65535, 1200 + (uint32)(i % 200), 1000, 640);
  }

  struct tcp_event *kbuf = (struct tcp_event *)kalloc();
  if (!kbuf)
    return -1;

  uint32 cur_seq = 0;
  int want = tcp_events_start_seq(TCP_EVENT_RING_SIZE, &cur_seq);
  if (want != TCP_EVENT_RING_SIZE) {
    printk("tcp_events_selftest: expected %d events, got %d\n",
           TCP_EVENT_RING_SIZE, want);
    kfree((void *)kbuf);
    return -1;
  }

  // Doc theo lo nho (64 entries/lo) xac minh thu tu tang dan lien tuc sau wrap
  int total_read = 0;
  uint32 expected_seq = cur_seq;
  while (total_read < want) {
    int remain = want - total_read;
    int chunk = (remain > 64) ? 64 : remain;
    int got = tcp_events_copy_batch(cur_seq, kbuf, chunk);
    if (got <= 0)
      break;
    for (int i = 0; i < got; i++) {
      if (kbuf[i].seq != expected_seq) {
        printk("tcp_events_selftest: seq gap expected=%u got=%u\n",
               expected_seq, kbuf[i].seq);
        kfree((void *)kbuf);
        return -1;
      }
      expected_seq++;
    }
    cur_seq = expected_seq;
    total_read += got;
  }
  kfree((void *)kbuf);

  if (total_read != TCP_EVENT_RING_SIZE) {
    printk("tcp_events_selftest: incomplete batch read %d/%d\n",
           total_read, TCP_EVENT_RING_SIZE);
    return -1;
  }

  // Lam sach du lieu gia lap trong ring nhung giu next_seq tang don dieu
  acquire(&tcp_ev_ring.lock);
  tcp_ev_ring.head = 0;
  tcp_ev_ring.count = 0;
  release(&tcp_ev_ring.lock);

  struct net_audit audit;
  net_audit_collect(&audit, 0);
  if (mbuf_free_count() != mbuf_before || audit.leaked != 0) {
    printk("tcp_events_selftest: mbuf mismatch before=%d after=%d leaked=%d\n",
           mbuf_before, mbuf_free_count(), audit.leaked);
    return -1;
  }

  printk("tcp_events_selftest: PASS (ring=%d wrapped %d->%d, fsm_active=%u, leaked=0)\n",
         TCP_EVENT_RING_SIZE, total_push, total_read, fsm.total_active);
  return 0;
}
