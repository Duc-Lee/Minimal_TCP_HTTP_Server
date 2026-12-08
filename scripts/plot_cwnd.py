import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_PNG = PROJECT_ROOT / "artifacts" / "cwnd_plot.png"


PHASE_COLORS = {
    "STARTUP": ("#dcfce7", "#15803d"),
    "DRAIN": ("#fef3c7", "#b45309"),
    "PROBE_BW": ("#dbeafe", "#1d4ed8"),
    "PROBE_RTT": ("#f3e8ff", "#7e22ce"),
}

SERIES_PALETTE = [
    ("#1f77b4", "#174f78"),  # Blue (BBR / primary)
    ("#ff7f0e", "#b35000"),  # Orange (Reno)
    ("#6b7280", "#374151"),  # Gray (Basic)
    ("#10b981", "#047857"),  # Emerald
]


def _parse_bbr_phase(event, bbr_state=None):
    if bbr_state is not None:
        return {0: "STARTUP", 1: "DRAIN", 2: "PROBE_BW", 3: "PROBE_RTT"}.get(bbr_state)
    upper = (event or "").upper()
    for phase in ("STARTUP", "DRAIN", "PROBE_BW", "PROBE_RTT"):
        if phase in upper:
            return phase
    return None


def _build_trace(
    events,
    cwnds,
    ssthreshs,
    ticks,
    t_us,
    rtts_us,
    kbps_list,
    phases,
    cc_algo=None,
):
    fr_indices, fr_cwnds = [], []
    to_indices, to_cwnds = [], []
    is_bbr = False
    is_basic = False

    for idx, (event, cwnd) in enumerate(zip(events, cwnds)):
        if event.startswith("BBR_") or phases[idx] is not None:
            is_bbr = True
        if event.startswith("BASIC_"):
            is_basic = True
        if event in ("FAST_RETRANSMIT", "FAST_RETX", "BBR_FAST_RETX"):
            fr_indices.append(idx)
            fr_cwnds.append(cwnd)
        elif event in ("TIMEOUT", "BBR_TIMEOUT", "BASIC_TIMEOUT"):
            to_indices.append(idx)
            to_cwnds.append(cwnd)

    if cc_algo is None:
        cc_algo = "BBR" if is_bbr else ("Basic" if is_basic else "Reno")

    # Chuan hoa truc thoi gian tuong doi (giay): uu tien t_us (microsecond), fallback ticks (100ms)
    valid_us = [u for u in t_us if u is not None and u > 0]
    if len(valid_us) >= 2 and valid_us[-1] > valid_us[0]:
        start_us = valid_us[0]
        rel_s = [((u - start_us) / 1_000_000.0) if (u is not None and u >= start_us) else 0.0 for u in t_us]
    elif len(ticks) >= 2 and max(ticks) > min(ticks):
        start_tick = ticks[0]
        rel_s = [max(0.0, (tick - start_tick) * 0.1) for tick in ticks]
    else:
        rel_s = [float(i) for i in range(len(cwnds))]

    duration_s = rel_s[-1] if rel_s else 0.0
    positive_kbps = sorted(k for k in kbps_list if k > 0)
    if positive_kbps:
        mid = len(positive_kbps) // 2
        avg_kbps = (
            float(positive_kbps[mid])
            if (len(positive_kbps) % 2)
            else (positive_kbps[mid - 1] + positive_kbps[mid]) / 2.0
        )
    else:
        avg_kbps = 0.0

    return {
        "events": events,
        "cwnds": cwnds,
        "ssthreshs": ssthreshs,
        "ticks": ticks,
        "t_us": t_us,
        "rel_s": rel_s,
        "rtt_us": rtts_us,
        "kbps": kbps_list,
        "phases": phases,
        "fr_indices": fr_indices,
        "fr_cwnds": fr_cwnds,
        "to_indices": to_indices,
        "to_cwnds": to_cwnds,
        "is_bbr": is_bbr or cc_algo == "BBR",
        "cc_algo": cc_algo,
        "duration_s": duration_s,
        "avg_kbps": avg_kbps,
    }


def parse_json_events(payload, cc_hint=None):
    if isinstance(payload, str):
        payload = json.loads(payload)
    items = payload.get("events") or payload.get("samples") or []
    events, cwnds, ssthreshs = [], [], []
    ticks, t_us, rtts_us, kbps_list, phases = [], [], [], [], []
    detected_cc = cc_hint or payload.get("cc_name")

    for idx, item in enumerate(items):
        event = str(item.get("ev") or item.get("event") or "TRACE")
        cc = item.get("cc") or detected_cc
        if cc == "BBR" and not event.startswith("BBR_") and item.get("phase"):
            phase_name = str(item["phase"])
            if event == "INIT":
                event = f"BBR_{phase_name}"
        events.append(event)
        cwnds.append(int(item.get("cwnd", 0)))
        ssthreshs.append(int(item.get("ssthresh", 65535)))

        time_us = int(item.get("t_us", 0) or 0)
        if time_us == 0 and item.get("t"):
            time_us = int(item["t"]) * 1000
        t_us.append(time_us)
        ticks.append(int(time_us // 100_000) if time_us > 0 else idx)
        rtts_us.append(int(item.get("rtt_us", 0) or 0))
        kbps_list.append(int(item.get("kbps", 0) or 0))

        raw_phase = item.get("phase")
        phase = (
            _parse_bbr_phase(event if not raw_phase else str(raw_phase))
            if (cc == "BBR" or raw_phase in ("STARTUP", "DRAIN", "PROBE_BW", "PROBE_RTT"))
            else None
        )
        if cc != "BBR" and not event.startswith("BBR_"):
            phase = None
        phases.append(phase)
        if cc and not detected_cc:
            detected_cc = cc

    if not cwnds:
        return None
    return _build_trace(
        events, cwnds, ssthreshs, ticks, t_us, rtts_us, kbps_list, phases, cc_algo=detected_cc
    )


def parse_log(filepath, fail_on_empty=True, cc_hint=None):
    # Trich xuat cwnd, ssthresh, rtt_us, kbps, pha BBR va moc t_us tu log UART hoac JSON
    if not Path(filepath).exists():
        if fail_on_empty:
            print(f"Error: file '{filepath}' khong ton tai")
            sys.exit(1)
        return None

    with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
        text = f.read()

    stripped = text.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            parsed_json = json.loads(stripped)
            if isinstance(parsed_json, list):
                parsed_json = {"events": parsed_json}
            trace = parse_json_events(parsed_json, cc_hint=cc_hint)
            if trace:
                return trace
        except json.JSONDecodeError:
            pass

    line_re = re.compile(
        r"(?:\[CWND\]\s+tick=(\d+)\s+event=(\S+)|cwnd:\s+t=(\d+)\s+(\S+))\s+cwnd=(\d+)\s+ssthresh=(\d+)"
    )
    rtt_re = re.compile(r"\brtt_us=(\d+)")
    kbps_re = re.compile(r"\bkbps=(\d+)")
    phase_re = re.compile(r"\bphase=(\d+)")
    time_us_re = re.compile(r"\bt_us=(\d+)")

    events, cwnds, ssthreshs = [], [], []
    ticks, t_us, rtts_us, kbps_list, phases = [], [], [], [], []

    for line in text.splitlines():
        match = line_re.search(line)
        if not match:
            continue
        tick = int(match.group(1) if match.group(1) is not None else match.group(3))
        event = match.group(2) if match.group(1) is not None else match.group(4)
        cwnd = int(match.group(5))
        ssthresh = int(match.group(6))

        rtt_match = rtt_re.search(line)
        kbps_match = kbps_re.search(line)
        phase_match = phase_re.search(line)
        time_match = time_us_re.search(line)

        events.append(event)
        cwnds.append(cwnd)
        ssthreshs.append(ssthresh)
        ticks.append(tick)
        t_us.append(int(time_match.group(1)) if time_match else 0)
        rtts_us.append(int(rtt_match.group(1)) if rtt_match else 0)
        kbps_list.append(int(kbps_match.group(1)) if kbps_match else 0)

        phase_num = int(phase_match.group(1)) if phase_match else None
        is_bbr_line = event.startswith("BBR_") or cc_hint == "BBR"
        phases.append(_parse_bbr_phase(event, phase_num if is_bbr_line else None))

    if not cwnds:
        if fail_on_empty:
            print(f"Error: khong tim thay du lieu cwnd trong '{filepath}'")
            sys.exit(1)
        return None

    return _build_trace(
        events, cwnds, ssthreshs, ticks, t_us, rtts_us, kbps_list, phases, cc_algo=cc_hint
    )


def _resolve_font(pattern, fallbacks):
    fc_match = shutil.which("fc-match")
    if fc_match:
        try:
            res = subprocess.run(
                [fc_match, "-f", "%{file}", pattern],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2,
            )
            candidate = res.stdout.strip()
            if candidate and Path(candidate).is_file():
                return candidate
        except (OSError, subprocess.SubprocessError):
            pass
    for path in fallbacks:
        if Path(path).is_file():
            return path
    return None


def load_fonts():
    from PIL import ImageFont

    regular = _resolve_font(
        "sans-serif:style=Regular",
        (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/System/Library/Fonts/Supplemental/Arial.ttf",
        ),
    )
    bold = _resolve_font(
        "sans-serif:style=Bold",
        (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        ),
    )
    if regular and bold:
        return (
            ImageFont.truetype(bold, 17),
            ImageFont.truetype(regular, 12),
            ImageFont.truetype(regular, 11),
        )
    fallback = ImageFont.load_default()
    return fallback, fallback, fallback


def _draw_dashed_line(draw, p1, p2, fill, width=2, dash=8, gap=5):
    x1, y1 = p1
    x2, y2 = p2
    dx = x2 - x1
    dy = y2 - y1
    dist = (dx * dx + dy * dy) ** 0.5
    if dist < 1:
        return
    steps = int(dist / (dash + gap)) + 1
    for i in range(steps):
        t0 = (i * (dash + gap)) / dist
        t1 = min(1.0, (i * (dash + gap) + dash) / dist)
        if t0 >= 1.0:
            break
        draw.line(
            [(x1 + dx * t0, y1 + dy * t0), (x1 + dx * t1, y1 + dy * t1)],
            fill=fill,
            width=width,
        )


def _find_phase_spans(data, x_coords):
    # Nhom cac doan pha BBR lien tiep thanh dai to nen [(x0, x1, phase), ...]
    phases = data.get("phases") or []
    spans = []
    if not any(phases) or len(x_coords) != len(phases):
        return spans
    current_phase = phases[0]
    start_idx = 0
    for idx in range(1, len(phases)):
        if phases[idx] != current_phase:
            if current_phase in PHASE_COLORS:
                x0 = x_coords[start_idx]
                x1 = x_coords[idx]
                spans.append((x0, max(x0 + 2, x1), current_phase))
            current_phase = phases[idx]
            start_idx = idx
    if current_phase in PHASE_COLORS and x_coords:
        x0 = x_coords[start_idx]
        x1 = x_coords[-1]
        spans.append((x0, max(x0 + 2, x1), current_phase))
    return spans


def _draw_phase_bands(draw, spans, top, plot_h, tick_font, label_bands=True):
    labeled = set()
    for x0, x1, phase in spans:
        bg_color, fg_color = PHASE_COLORS[phase]
        draw.rectangle([x0, top, x1, top + plot_h], fill=bg_color)
        draw.line([(x0, top), (x0, top + plot_h)], fill=fg_color, width=1)
        if label_bands and (x1 - x0) >= 48 and phase not in labeled:
            draw.text((x0 + 4, top + 4), phase, fill=fg_color, font=tick_font)
            labeled.add(phase)


def _draw_axes_grid(draw, box, max_y, max_x, y_ticks, x_ticks, tick_font, y_unit="", x_fmt=None):
    left, top, plot_w, plot_h = box
    safe_max_y = max_y if max_y > 0 else 1.0
    for i in range(y_ticks + 1):
        y_val = safe_max_y * i / y_ticks
        y = top + plot_h - (y_val / safe_max_y) * plot_h
        _draw_dashed_line(draw, (left, y), (left + plot_w, y), "#dddddd", width=1, dash=5, gap=4)
        label = f"{int(round(y_val))}{y_unit}"
        bbox = draw.textbbox((0, 0), label, font=tick_font)
        draw.text((left - (bbox[2] - bbox[0]) - 8, y - 6), label, fill="#333333", font=tick_font)

    for i in range(x_ticks + 1):
        frac = i / x_ticks
        x = left + frac * plot_w
        _draw_dashed_line(draw, (x, top), (x, top + plot_h), "#e8e8e8", width=1, dash=5, gap=4)
        x_val = max_x * frac
        label = x_fmt(x_val) if x_fmt else f"{int(round(x_val))}"
        bbox = draw.textbbox((0, 0), label, font=tick_font)
        draw.text((x - (bbox[2] - bbox[0]) / 2, top + plot_h + 6), label, fill="#333333", font=tick_font)

    draw.rectangle([left, top, left + plot_w, top + plot_h], outline="#333333", width=2)


def _render_png(data, output_png, title):
    from PIL import Image, ImageDraw

    width, height = 1080, 560
    left, right, top, bottom = 92, 36, 58, 64
    plot_w, plot_h = width - left - right, height - top - bottom

    img = Image.new("RGB", (width, height), "#ffffff")
    draw = ImageDraw.Draw(img)
    title_font, label_font, tick_font = load_fonts()

    cwnds = data["cwnds"]
    ssthreshs = data["ssthreshs"]
    count = len(cwnds)
    max_y = max(max(cwnds), max(ssthreshs), 65535)
    max_y = int(((max_y + 4999) // 5000) * 5000)

    def px(idx):
        return left if count <= 1 else left + (idx / (count - 1)) * plot_w

    def py(val):
        return top + plot_h - (val / max_y) * plot_h

    # To vung nen 4 pha BBR truoc khi ve luoi
    x_coords = [px(i) for i in range(count)]
    spans = _find_phase_spans(data, x_coords) if data.get("is_bbr") else []
    if spans:
        _draw_phase_bands(draw, spans, top, plot_h, tick_font, label_bands=True)

    xticks = min(8, max(2, count - 1))
    _draw_axes_grid(draw, (left, top, plot_w, plot_h), max_y, max(1, count - 1), 5, xticks, tick_font)

    # Tieu de va nhan truc
    title_box = draw.textbbox((0, 0), title, font=title_font)
    draw.text(((width - (title_box[2] - title_box[0])) / 2, 16), title, fill="#111111", font=title_font)
    x_label = "Timeline (Event Index)"
    x_box = draw.textbbox((0, 0), x_label, font=label_font)
    draw.text((left + (plot_w - (x_box[2] - x_box[0])) / 2, height - 28), x_label, fill="#222222", font=label_font)
    draw.text((12, top + plot_h / 2 - 10), "Bytes", fill="#222222", font=label_font)

    # Duong ssthresh (cam net dut)
    ssthresh_pts = [(px(i), py(ssthreshs[i])) for i in range(count)]
    for i in range(len(ssthresh_pts) - 1):
        _draw_dashed_line(draw, ssthresh_pts[i], ssthresh_pts[i + 1], "#ff7f0e", width=2, dash=8, gap=5)

    # Duong cwnd (xanh duong dam)
    cwnd_pts = [(px(i), py(cwnds[i])) for i in range(count)]
    if len(cwnd_pts) >= 2:
        draw.line(cwnd_pts, fill="#1f77b4", width=3)

    # Diem Fast Retransmit (cham tron do) & RTO Timeout (hinh vuong tim)
    last_fr_x = -999
    for idx, val in zip(data["fr_indices"], data["fr_cwnds"]):
        x, y = px(idx), py(val)
        draw.ellipse([x - 5, y - 5, x + 5, y + 5], fill="#d62728", outline="#ffffff", width=1)
        if x - last_fr_x >= 120:
            draw.text((x + 6, max(top + 2, y - 14)), "FR", fill="#b91c1c", font=tick_font)
            last_fr_x = x

    last_rto_x = -999
    for idx, val in zip(data["to_indices"], data["to_cwnds"]):
        x, y = px(idx), py(val)
        draw.rectangle([x - 5, y - 5, x + 5, y + 5], fill="#9467bd", outline="#ffffff", width=1)
        if x - last_rto_x >= 180:
            draw.text((x + 6, max(top + 2, y - 14)), "RTO", fill="#6b21a8", font=tick_font)
            last_rto_x = x

    # Hop chu giai (Legend)
    legend_items = [("cwnd", "line", "#1f77b4"), ("ssthresh", "dash", "#ff7f0e")]
    if data["fr_indices"]:
        legend_items.append((f"Fast Retx ({len(data['fr_indices'])})", "dot", "#d62728"))
    if data["to_indices"]:
        legend_items.append((f"RTO Timeout ({len(data['to_indices'])})", "sq", "#9467bd"))
    for phase_name in PHASE_COLORS:
        if any(p == phase_name for p in data.get("phases", [])):
            legend_items.append((phase_name, "band", PHASE_COLORS[phase_name][0]))

    legend_x = left + plot_w - 208
    legend_y = top + 12
    legend_h = 20 * len(legend_items) + 12
    draw.rectangle([legend_x, legend_y, legend_x + 198, legend_y + legend_h], fill="#ffffff", outline="#bbbbbb", width=1)
    for k, (name, kind, color) in enumerate(legend_items):
        cy = legend_y + 16 + k * 20
        if kind == "line":
            draw.line([(legend_x + 10, cy), (legend_x + 34, cy)], fill=color, width=3)
        elif kind == "dash":
            _draw_dashed_line(draw, (legend_x + 10, cy), (legend_x + 34, cy), color, width=2, dash=6, gap=4)
        elif kind == "dot":
            draw.ellipse([legend_x + 18, cy - 4, legend_x + 26, cy + 4], fill=color)
        elif kind == "sq":
            draw.rectangle([legend_x + 18, cy - 4, legend_x + 26, cy + 4], fill=color)
        else:
            draw.rectangle([legend_x + 12, cy - 5, legend_x + 32, cy + 5], fill=color, outline="#999999")
        draw.text((legend_x + 42, cy - 7), name, fill="#222222", font=tick_font)

    img.save(output_png, format="PNG")
    print(f"Saved plot: {output_png}")


def _render_svg(data, output_svg, title):
    width, height = 1040, 520
    left, right, top, bottom = 85, 30, 50, 55
    plot_w, plot_h = width - left - right, height - top - bottom
    cwnds = data["cwnds"]
    ssthreshs = data["ssthreshs"]
    count = len(cwnds)
    max_y = max(max(cwnds), max(ssthreshs), 65535)
    max_y = int(((max_y + 4999) // 5000) * 5000)

    def px(idx):
        return left if count <= 1 else left + (idx / (count - 1)) * plot_w

    def py(val):
        return top + plot_h - (val / max_y) * plot_h

    x_coords = [px(i) for i in range(count)]
    spans = _find_phase_spans(data, x_coords) if data.get("is_bbr") else []
    cwnd_poly = " ".join(f"{px(i):.1f},{py(cwnds[i]):.1f}" for i in range(count))
    ssthresh_poly = " ".join(f"{px(i):.1f},{py(ssthreshs[i]):.1f}" for i in range(count))

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        f'<text x="{width/2}" y="28" text-anchor="middle" font-family="sans-serif" font-size="18" font-weight="bold">{html.escape(title)}</text>',
    ]
    for x0, x1, phase in spans:
        bg_color, fg_color = PHASE_COLORS[phase]
        lines.append(f'<rect x="{x0:.1f}" y="{top}" width="{x1-x0:.1f}" height="{plot_h}" fill="{bg_color}" opacity="0.85"/>')
        if (x1 - x0) >= 48:
            lines.append(f'<text x="{x0+4:.1f}" y="{top+14}" font-family="sans-serif" font-size="10" fill="{fg_color}">{phase}</text>')

    lines.append(f'<rect x="{left}" y="{top}" width="{plot_w}" height="{plot_h}" fill="none" stroke="#333" stroke-width="1.5"/>')
    for i in range(6):
        y_val = int(max_y * i / 5)
        y = py(y_val)
        lines.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left+plot_w}" y2="{y:.1f}" stroke="#ddd" stroke-dasharray="4,4"/>')
        lines.append(f'<text x="{left-8}" y="{y+4:.1f}" text-anchor="end" font-family="sans-serif" font-size="11">{y_val}</text>')

    lines.append(f'<polyline fill="none" stroke="#ff7f0e" stroke-width="1.8" stroke-dasharray="7,5" points="{ssthresh_poly}"/>')
    lines.append(f'<polyline fill="none" stroke="#1f77b4" stroke-width="2.2" points="{cwnd_poly}"/>')
    for idx, val in zip(data["fr_indices"], data["fr_cwnds"]):
        lines.append(f'<circle cx="{px(idx):.1f}" cy="{py(val):.1f}" r="4.5" fill="#d62728"/>')
    for idx, val in zip(data["to_indices"], data["to_cwnds"]):
        x, y = px(idx), py(val)
        lines.append(f'<rect x="{x-4:.1f}" y="{y-4:.1f}" width="8" height="8" fill="#9467bd"/>')
    lines.append("</svg>")

    with open(output_svg, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"Saved plot: {output_svg}")


def _series_color(label, idx):
    upper = label.upper()
    if "BBR" in upper:
        return ("#1f77b4", "#174f78")
    if "RENO" in upper:
        return ("#ff7f0e", "#b35000")
    if "BASIC" in upper:
        return ("#6b7280", "#374151")
    return SERIES_PALETTE[idx % len(SERIES_PALETTE)]


def _resolve_x_axis(data, align="auto"):
    rel_s = data["rel_s"]
    has_time = len(rel_s) >= 2 and data["duration_s"] > 0.05
    if align == "progress" or (align == "auto" and not has_time):
        count = len(data["cwnds"])
        return [100.0 * i / max(1, count - 1) for i in range(count)], False
    return rel_s, True


def _clip_series(xs, ys, max_x):
    clipped_x, clipped_y = [], []
    for i, (x, y) in enumerate(zip(xs, ys)):
        if x <= max_x:
            clipped_x.append(x)
            clipped_y.append(y)
        else:
            if i > 0 and clipped_x:
                x0, y0 = xs[i - 1], ys[i - 1]
                if x > x0:
                    frac = (max_x - x0) / (x - x0)
                    clipped_x.append(max_x)
                    clipped_y.append(y0 + frac * (y - y0))
            break
    return clipped_x, clipped_y


def plot_comparison(
    series_list,
    output_png,
    title="TCP Basic vs TCP Reno vs Google BBR Comparison (10% Loss)",
    align="auto",
    show_gui=True,
    show_terminal=False,
    term_width=0,
):
    # Ve bieu do chong nhieu thuat toan: Top=cwnd + BBR phase shading, Bottom=Throughput KB/s
    from PIL import Image, ImageDraw

    width, height = 1160, 720
    left, right = 112, 36
    top1, plot_h1 = 62, 340
    gap = 54
    top2, plot_h2 = top1 + plot_h1 + gap, 180
    plot_w = width - left - right

    img = Image.new("RGB", (width, height), "#ffffff")
    draw = ImageDraw.Draw(img)
    title_font, label_font, tick_font = load_fonts()

    # Tieu de
    title_box = draw.textbbox((0, 0), title, font=title_font)
    draw.text(((width - (title_box[2] - title_box[0])) / 2, 16), title, fill="#111111", font=title_font)

    # Tinh truc X va truc Y chung
    x_arrays = []
    use_seconds = True
    for _, data in series_list:
        xs, is_sec = _resolve_x_axis(data, align=align)
        x_arrays.append(xs)
        if not is_sec:
            use_seconds = False

    if not use_seconds:
        x_arrays = [
            [100.0 * i / max(1, len(d["cwnds"]) - 1) for i in range(len(d["cwnds"]))]
            for _, d in series_list
        ]

    raw_max_x = max((max(xs) if xs else 1.0) for xs in x_arrays)
    max_x = raw_max_x if raw_max_x > 0 else 1.0
    stalled_note = None
    if use_seconds and len(series_list) >= 2:
        non_basic = [
            max(xs) for (label, _), xs in zip(series_list, x_arrays)
            if "BASIC" not in label.upper() and xs
        ]
        if non_basic:
            comp_max = max(non_basic)
            if comp_max > 0 and max_x > comp_max * 2.2:
                max_x = max(5.0, round(comp_max * 1.15, 1))
                stalled_note = f"Basic (22.4KB co dinh) tiep tuc treo RTO toi >{raw_max_x:.0f}s ->"

    max_cwnd = max(max(d["cwnds"]) for _, d in series_list)
    max_cwnd = max(65535, int(((max_cwnd + 4999) // 5000) * 5000))
    max_kbps = max((max(d["kbps"]) if d["kbps"] else 0) for _, d in series_list)
    has_kbps = max_kbps > 0
    if not has_kbps:
        # Neu log cu khong co cot kbps, hien thi ssthresh/cwnd ratio hoac fallback 1000 KB/s
        max_kbps = 1000
    else:
        max_kbps = max(200, int(((max_kbps + 99) // 100) * 100))

    def map_x(val):
        return left + min(1.0, max(0.0, val / max_x)) * plot_w

    def map_y1(val):
        return top1 + plot_h1 - (val / max_cwnd) * plot_h1

    def map_y2(val):
        return top2 + plot_h2 - (val / max_kbps) * plot_h2

    # Ve dai pha BBR phia sau neu co BBR trong tap so sanh
    for (_, data), xs in zip(series_list, x_arrays):
        if data.get("is_bbr"):
            x_px = [map_x(x) for x in xs]
            spans = _find_phase_spans(data, x_px)
            _draw_phase_bands(draw, spans, top1, plot_h1, tick_font, label_bands=True)
            break

    x_fmt = (lambda v: f"{v:.1f}s") if use_seconds else (lambda v: f"{v:.0f}%")
    _draw_axes_grid(draw, (left, top1, plot_w, plot_h1), max_cwnd, max_x, 5, 8, tick_font, x_fmt=x_fmt)
    _draw_axes_grid(draw, (left, top2, plot_w, plot_h2), max_kbps, max_x, 4, 8, tick_font, x_fmt=x_fmt)

    draw.text((12, top1 + plot_h1 / 2 - 12), "cwnd (B)", fill="#222222", font=label_font)
    draw.text((12, top2 + plot_h2 / 2 - 12), "Rate KB/s" if has_kbps else "RTT (ms)", fill="#222222", font=label_font)
    draw.text((left + 6, top1 - 18), "1. Bien thien Cua so Tac nghen cwnd (co to vung pha BBR)", fill="#111827", font=label_font)
    sub_title = "2. Toc do chuyen phat tuc thoi (Delivery Rate KB/s)" if has_kbps else "2. Mat do su kien RTT (ms)"
    draw.text((left + 6, top2 - 18), sub_title, fill="#111827", font=label_font)

    # Ve duong cong & su kien cua tung thuat toan (clip theo max_x)
    for idx, ((label, data), xs) in enumerate(zip(series_list, x_arrays)):
        color, _ = _series_color(label, idx)
        clipped_x, clipped_y = _clip_series(xs, data["cwnds"], max_x)
        cwnd_pts = [(map_x(x), map_y1(c)) for x, c in zip(clipped_x, clipped_y)]
        if len(cwnd_pts) >= 2:
            draw.line(cwnd_pts, fill=color, width=3)

        # Marker Fast Retx & Timeout
        for ev_idx, val in zip(data["fr_indices"], data["fr_cwnds"]):
            if xs[ev_idx] > max_x:
                continue
            mx, my = map_x(xs[ev_idx]), map_y1(val)
            draw.ellipse([mx - 4, my - 4, mx + 4, my + 4], fill="#d62728", outline="#ffffff", width=1)
        for ev_idx, val in zip(data["to_indices"], data["to_cwnds"]):
            if xs[ev_idx] > max_x:
                continue
            mx, my = map_x(xs[ev_idx]), map_y1(val)
            draw.rectangle([mx - 4, my - 4, mx + 4, my + 4], fill="#9467bd", outline="#ffffff", width=1)

        if has_kbps:
            valid_pairs = [(x, k) for x, k in zip(xs, data["kbps"]) if k > 0]
            rate_x, rate_y = _clip_series([p[0] for p in valid_pairs], [p[1] for p in valid_pairs], max_x)
            rate_pts = [(map_x(x), map_y2(k)) for x, k in zip(rate_x, rate_y)]
            if len(rate_pts) >= 2:
                draw.line(rate_pts, fill=color, width=2)
        else:
            rtts_ms = [min(max_kbps, r / 1000.0) for r in data["rtt_us"]]
            valid_pairs = [(x, r) for x, r in zip(xs, rtts_ms) if r > 0]
            rtt_x, rtt_y = _clip_series([p[0] for p in valid_pairs], [p[1] for p in valid_pairs], max_x)
            rtt_pts = [(map_x(x), map_y2(r)) for x, r in zip(rtt_x, rtt_y)]
            if len(rtt_pts) >= 2:
                draw.line(rtt_pts, fill=color, width=2)

    if stalled_note:
        note_box = draw.textbbox((0, 0), stalled_note, font=tick_font)
        draw.text((left + plot_w - (note_box[2] - note_box[0]) - 8, map_y1(16 * 1400) - 18), stalled_note, fill="#4b5563", font=tick_font)

    # Legend o goc tren phai cua panel 1 (tinh be rong dong chong cat chu)
    legend_entries = []
    for label, data in series_list:
        dur = f"{data['duration_s']:.2f}s" if use_seconds and data["duration_s"] > 0 else f"{len(data['cwnds'])} ev"
        bw = f", med {data['avg_kbps']:.0f} KB/s" if data["avg_kbps"] > 0 else ""
        legend_entries.append((label, f"{label} ({dur}{bw})"))

    max_legend_text = max(
        draw.textbbox((0, 0), text, font=tick_font)[2] for _, text in legend_entries
    )
    legend_w = max(290, max_legend_text + 56)
    legend_x = left + plot_w - legend_w - 10
    legend_y = top1 + 10
    legend_h = 22 * len(series_list) + 46
    draw.rectangle([legend_x, legend_y, legend_x + legend_w, legend_y + legend_h], fill="#ffffff", outline="#bbbbbb", width=1)
    for k, (label, text) in enumerate(legend_entries):
        color, _ = _series_color(label, k)
        cy = legend_y + 15 + k * 22
        draw.line([(legend_x + 10, cy), (legend_x + 34, cy)], fill=color, width=3)
        draw.text((legend_x + 42, cy - 7), text, fill="#111111", font=tick_font)

    marker_y = legend_y + 15 + len(series_list) * 22
    draw.ellipse([legend_x + 18, marker_y - 4, legend_x + 26, marker_y + 4], fill="#d62728")
    draw.text((legend_x + 42, marker_y - 7), "Fast Retransmit", fill="#333333", font=tick_font)
    rto_y = marker_y + 18
    draw.rectangle([legend_x + 18, rto_y - 4, legend_x + 26, rto_y + 4], fill="#9467bd")
    draw.text((legend_x + 42, rto_y - 7), "RTO Timeout", fill="#333333", font=tick_font)

    # Thanh tom tat chan trang
    x_label = "Thoi gian tuong doi (giay)" if use_seconds else "Tien do chuoi su kien (%)"
    x_box = draw.textbbox((0, 0), x_label, font=label_font)
    draw.text((left + (plot_w - (x_box[2] - x_box[0])) / 2, height - 30), x_label, fill="#222222", font=label_font)

    out_path = Path(output_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")
    print(f"Saved comparison plot: {output_png}")

    if show_gui:
        open_image_viewer(output_png)
    if show_terminal:
        display_in_terminal(img, caption=f"{title} ({output_png})", width=term_width)


def write_interactive_html(series_list, output_html, title="xv6-riscv TCP Congestion Control Interactive Report"):
    # Xuat bao cao HTML5 doc lap 100% (nhung JSON + Canvas + hover/zoom/pan + bang su kien)
    payload = []
    for idx, (label, data) in enumerate(series_list):
        color, _ = _series_color(label, idx)
        xs_sec, is_sec = _resolve_x_axis(data, align="auto")
        valid_rtts = [r for r in data["rtt_us"] if r > 0]
        avg_rtt_ms = (sum(valid_rtts) / len(valid_rtts) / 1000.0) if valid_rtts else 0.0
        min_rtt_ms = (min(valid_rtts) / 1000.0) if valid_rtts else 0.0
        payload.append({
            "label": label,
            "color": color,
            "cc_algo": data["cc_algo"],
            "is_bbr": bool(data["is_bbr"]),
            "duration_s": round(data["duration_s"], 3),
            "avg_kbps": round(data["avg_kbps"], 1),
            "avg_rtt_ms": round(avg_rtt_ms, 2),
            "min_rtt_ms": round(min_rtt_ms, 2),
            "max_cwnd": max(data["cwnds"]) if data["cwnds"] else 0,
            "fr_count": len(data["fr_indices"]),
            "to_count": len(data["to_indices"]),
            "has_seconds": is_sec,
            "x_sec": [round(v, 4) for v in xs_sec],
            "cwnds": data["cwnds"],
            "ssthreshs": data["ssthreshs"],
            "rtt_us": data["rtt_us"],
            "kbps": data["kbps"],
            "events": data["events"],
            "phases": data["phases"],
        })

    data_json = json.dumps(payload, ensure_ascii=True).replace("</", "<\\/")
    esc_title = html.escape(title)

    html_doc = f"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8">
<title>{esc_title}</title>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --line:#334155; --txt:#e2e8f0; --muted:#94a3b8; --acc:#38bdf8; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif; background:var(--bg); color:var(--txt); padding:20px; }}
  h1 {{ margin:0 0 6px; font-size:20px; }}
  .sub {{ color:var(--muted); font-size:13px; margin-bottom:16px; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:12px; margin-bottom:16px; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:12px 14px; }}
  .card .ttl {{ font-size:13px; font-weight:700; display:flex; align-items:center; gap:8px; margin-bottom:8px; }}
  .dot {{ width:10px; height:10px; border-radius:50%; display:inline-block; }}
  .stat {{ display:flex; justify-content:space-between; font-size:12px; margin:3px 0; color:var(--muted); }}
  .stat b {{ color:var(--txt); }}
  .toolbar {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:10px 14px; display:flex; flex-wrap:wrap; gap:12px; align-items:center; margin-bottom:14px; font-size:13px; }}
  label {{ display:inline-flex; align-items:center; gap:5px; cursor:pointer; }}
  select, button {{ background:#0f172a; color:var(--txt); border:1px solid var(--line); border-radius:6px; padding:5px 10px; cursor:pointer; font-size:12px; }}
  button:hover {{ border-color:var(--acc); }}
  .chart-box {{ position:relative; background:var(--card); border:1px solid var(--line); border-radius:10px; padding:12px; margin-bottom:16px; }}
  canvas {{ width:100%; height:440px; display:block; cursor:crosshair; }}
  #tooltip {{ position:fixed; pointer-events:none; background:rgba(15,23,42,0.95); border:1px solid var(--acc); border-radius:8px; padding:8px 10px; font-size:12px; display:none; z-index:99; max-width:300px; box-shadow:0 6px 20px rgba(0,0,0,0.45); }}
  .legend-phases {{ display:flex; gap:12px; flex-wrap:wrap; font-size:11px; color:var(--muted); margin-top:8px; }}
  .sw {{ display:inline-block; width:12px; height:10px; border-radius:2px; vertical-align:middle; margin-right:4px; }}
  table {{ width:100%; border-collapse:collapse; font-size:12px; }}
  th, td {{ padding:6px 8px; border-bottom:1px solid var(--line); text-align:left; }}
  th {{ color:var(--acc); position:sticky; top:0; background:var(--card); }}
  .tbl-wrap {{ max-height:260px; overflow:auto; border:1px solid var(--line); border-radius:8px; }}
</style>
</head>
<body>
  <h1>{esc_title}</h1>
  <div class="sub">Tuong tac: Cuon chuot de Zoom, keo chuot de Pan, re chuot de xem chi tiet cwnd / ssthresh / RTT / Delivery Rate / BBR Phase</div>

  <div class="grid" id="cards"></div>

  <div class="toolbar">
    <div id="seriesToggles" style="display:flex;gap:12px;flex-wrap:wrap;"></div>
    <label><input type="checkbox" id="chkSsthresh" checked> Hien ssthresh</label>
    <label><input type="checkbox" id="chkPhases" checked> To pha BBR</label>
    <span>Truc X:
      <select id="xMode">
        <option value="time">Thoi gian (s)</option>
        <option value="progress">Tien do (%)</option>
        <option value="idx">Event Index</option>
      </select>
    </span>
    <span>Chi so phu:
      <select id="subMetric">
        <option value="kbps">Delivery Rate (KB/s)</option>
        <option value="rtt">RTT (us)</option>
      </select>
    </span>
    <button id="btnReset">Reset Zoom</button>
  </div>

  <div class="chart-box">
    <canvas id="chart"></canvas>
    <div class="legend-phases">
      <span><i class="sw" style="background:#dcfce7"></i>BBR STARTUP</span>
      <span><i class="sw" style="background:#fef3c7"></i>BBR DRAIN</span>
      <span><i class="sw" style="background:#dbeafe"></i>BBR PROBE_BW</span>
      <span><i class="sw" style="background:#f3e8ff"></i>BBR PROBE_RTT</span>
      <span><i class="sw" style="background:#ef4444;border-radius:50%"></i>Fast Retransmit</span>
      <span><i class="sw" style="background:#a855f7"></i>RTO Timeout</span>
    </div>
  </div>

  <div class="card">
    <div class="ttl">Nhat ky Su kien Kernel / Trace (Loc nhanh)
      <select id="evFilter" style="margin-left:auto">
        <option value="ALL">Tat ca su kien</option>
        <option value="LOSS">Chi FastRetx &amp; Timeout</option>
        <option value="PHASE">Chi doi pha BBR</option>
      </select>
    </div>
    <div class="tbl-wrap">
      <table>
        <thead><tr><th>Series</th><th>#</th><th>Time (s)</th><th>Event</th><th>Phase</th><th>cwnd (B / MSS)</th><th>ssthresh</th><th>RTT (us)</th><th>Rate (KB/s)</th></tr></thead>
        <tbody id="evBody"></tbody>
      </table>
    </div>
  </div>

  <div id="tooltip"></div>

<script>
const SERIES = {data_json};
const PHASE_BG = {{
  STARTUP: "rgba(34,197,94,0.13)",
  DRAIN: "rgba(245,158,11,0.15)",
  PROBE_BW: "rgba(59,130,246,0.12)",
  PROBE_RTT: "rgba(168,85,247,0.15)"
}};
const visible = SERIES.map(() => true);
let zoom = {{ x0: 0, x1: 1 }};
let dragStart = null;
let hoverFrac = null;

function escHtml(v) {{
  return String(v ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}}

function renderCards() {{
  const el = document.getElementById("cards");
  el.innerHTML = SERIES.map(s => `
    <div class="card">
      <div class="ttl"><span class="dot" style="background:${{escHtml(s.color)}}"></span>${{escHtml(s.label)}} (${{escHtml(s.cc_algo)}})</div>
      <div class="stat"><span>So mau:</span><b>${{s.cwnds.length}} events</b></div>
      <div class="stat"><span>Thoi gian:</span><b>${{s.duration_s}} s</b></div>
      <div class="stat"><span>Toc do TB:</span><b>${{s.avg_kbps}} KB/s</b></div>
      <div class="stat"><span>cwnd Max:</span><b>${{s.max_cwnd}} B (${{(s.max_cwnd/1400).toFixed(1)}} MSS)</b></div>
      <div class="stat"><span>RTT TB / Min:</span><b>${{s.avg_rtt_ms}} / ${{s.min_rtt_ms}} ms</b></div>
      <div class="stat"><span>FastRetx / RTO:</span><b>${{s.fr_count}} / ${{s.to_count}}</b></div>
    </div>`).join("");

  const tg = document.getElementById("seriesToggles");
  tg.innerHTML = SERIES.map((s, i) => `
    <label><input type="checkbox" checked onchange="visible[${{i}}]=this.checked;draw();renderTable();">
    <span class="dot" style="background:${{escHtml(s.color)}}"></span>${{escHtml(s.label)}}</label>`).join("");
}}

function getXArr(s) {{
  const mode = document.getElementById("xMode").value;
  if (mode === "time" && s.has_seconds) return s.x_sec;
  if (mode === "progress") {{
    const denom = Math.max(1, s.cwnds.length - 1);
    return s.cwnds.map((_, i) => +(100 * i / denom).toFixed(2));
  }}
  return s.cwnds.map((_, i) => i);
}}

function draw() {{
  const canvas = document.getElementById("chart");
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  canvas.width = Math.max(600, Math.floor(rect.width * dpr));
  canvas.height = Math.max(420, Math.floor(rect.height * dpr));
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  const W = rect.width, H = rect.height;

  ctx.fillStyle = "#0b1220";
  ctx.fillRect(0, 0, W, H);

  const ML = 72, MR = 20, MT = 20, PH1 = Math.floor(H * 0.56), GAP = 36, MT2 = MT + PH1 + GAP, PH2 = H - MT2 - 28;
  const PW = W - ML - MR;

  let maxX = 1, maxY1 = 65535, maxY2 = 200;
  const subKey = document.getElementById("subMetric").value;
  SERIES.forEach((s, i) => {{
    if (!visible[i]) return;
    const xs = getXArr(s);
    if (xs.length) maxX = Math.max(maxX, xs[xs.length - 1]);
    s.cwnds.forEach(c => maxY1 = Math.max(maxY1, c));
    s.ssthreshs.forEach(ss => maxY1 = Math.max(maxY1, ss));
    const arr2 = subKey === "kbps" ? s.kbps : s.rtt_us;
    arr2.forEach(v => maxY2 = Math.max(maxY2, v));
  }});

  const xMin = zoom.x0 * maxX, xMax = Math.max(xMin + 1e-6, zoom.x1 * maxX);
  const mapX = x => ML + ((x - xMin) / (xMax - xMin)) * PW;
  const mapY1 = y => MT + PH1 - (y / maxY1) * PH1;
  const mapY2 = y => MT2 + PH2 - (y / maxY2) * PH2;

  ctx.save();
  ctx.beginPath(); ctx.rect(ML, MT, PW, PH1); ctx.clip();
  if (document.getElementById("chkPhases").checked) {{
    const bbr = SERIES.find((s, i) => visible[i] && s.is_bbr);
    if (bbr) {{
      const xs = getXArr(bbr);
      for (let i = 0; i < bbr.phases.length - 1; i++) {{
        const ph = bbr.phases[i];
        if (!ph || !PHASE_BG[ph]) continue;
        const x0 = mapX(xs[i]), x1 = mapX(xs[i + 1]);
        ctx.fillStyle = PHASE_BG[ph];
        ctx.fillRect(x0, MT, Math.max(1, x1 - x0), PH1);
      }}
    }}
  }}

  // Grid Y1
  ctx.strokeStyle = "#1e293b"; ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {{
    const yv = maxY1 * i / 4, yy = mapY1(yv);
    ctx.beginPath(); ctx.moveTo(ML, yy); ctx.lineTo(ML + PW, yy); ctx.stroke();
  }}
  ctx.restore();

  // Labels Y1 & Y2
  ctx.fillStyle = "#94a3b8"; ctx.font = "11px sans-serif"; ctx.textAlign = "right";
  for (let i = 0; i <= 4; i++) {{
    const yv = Math.round(maxY1 * i / 4);
    ctx.fillText(yv, ML - 6, mapY1(yv) + 4);
  }}
  for (let i = 0; i <= 3; i++) {{
    const yv = Math.round(maxY2 * i / 3);
    ctx.fillText(yv, ML - 6, mapY2(yv) + 4);
  }}
  ctx.textAlign = "center";
  for (let i = 0; i <= 6; i++) {{
    const xv = xMin + (xMax - xMin) * i / 6;
    const xm = document.getElementById("xMode").value;
    const lbl = xm === "time" ? xv.toFixed(2) + "s" : (xm === "progress" ? xv.toFixed(0) + "%" : Math.round(xv));
    ctx.fillText(lbl, ML + PW * i / 6, MT2 + PH2 + 16);
  }}
  ctx.strokeStyle = "#475569";
  ctx.strokeRect(ML, MT, PW, PH1);
  ctx.strokeRect(ML, MT2, PW, PH2);

  // Curves
  const showSsth = document.getElementById("chkSsthresh").checked;
  SERIES.forEach((s, si) => {{
    if (!visible[si]) return;
    const xs = getXArr(s);

    // Panel 1: cwnd & ssthresh
    ctx.save(); ctx.beginPath(); ctx.rect(ML, MT, PW, PH1); ctx.clip();
    if (showSsth) {{
      ctx.strokeStyle = "#f59e0b"; ctx.setLineDash([5, 4]); ctx.lineWidth = 1.4;
      ctx.beginPath();
      xs.forEach((x, idx) => {{ const px = mapX(x), py = mapY1(s.ssthreshs[idx]); idx ? ctx.lineTo(px, py) : ctx.moveTo(px, py); }});
      ctx.stroke(); ctx.setLineDash([]);
    }}
    ctx.strokeStyle = s.color; ctx.lineWidth = 2.4;
    ctx.beginPath();
    xs.forEach((x, idx) => {{ const px = mapX(x), py = mapY1(s.cwnds[idx]); idx ? ctx.lineTo(px, py) : ctx.moveTo(px, py); }});
    ctx.stroke();

    xs.forEach((x, idx) => {{
      const ev = s.events[idx];
      if (ev.includes("FAST_RET")) {{
        ctx.fillStyle = "#ef4444"; ctx.beginPath(); ctx.arc(mapX(x), mapY1(s.cwnds[idx]), 4, 0, Math.PI * 2); ctx.fill();
      }} else if (ev.includes("TIMEOUT")) {{
        ctx.fillStyle = "#a855f7"; ctx.fillRect(mapX(x) - 4, mapY1(s.cwnds[idx]) - 4, 8, 8);
      }}
    }});
    ctx.restore();

    // Panel 2: kbps or rtt_us
    ctx.save(); ctx.beginPath(); ctx.rect(ML, MT2, PW, PH2); ctx.clip();
    const arr2 = subKey === "kbps" ? s.kbps : s.rtt_us;
    ctx.strokeStyle = s.color; ctx.lineWidth = 2;
    ctx.beginPath();
    let started = false;
    xs.forEach((x, idx) => {{
      if (arr2[idx] <= 0) return;
      const px = mapX(x), py = mapY2(arr2[idx]);
      if (!started) {{ ctx.moveTo(px, py); started = true; }} else ctx.lineTo(px, py);
    }});
    ctx.stroke();
    ctx.restore();
  }});

  if (hoverFrac !== null) {{
    const hx = ML + hoverFrac * PW;
    ctx.strokeStyle = "rgba(56,189,248,0.6)"; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(hx, MT); ctx.lineTo(hx, MT2 + PH2); ctx.stroke();
  }}
}}

function renderTable() {{
  const f = document.getElementById("evFilter").value;
  const rows = [];
  SERIES.forEach((s, si) => {{
    if (!visible[si]) return;
    s.events.forEach((ev, idx) => {{
      if (f === "LOSS" && !ev.includes("FAST_RET") && !ev.includes("TIMEOUT")) return;
      if (f === "PHASE" && !ev.startsWith("BBR_")) return;
      if (rows.length < 300) {{
        rows.push(`<tr><td style="color:${{escHtml(s.color)}}">${{escHtml(s.label)}}</td><td>${{idx}}</td><td>${{s.x_sec[idx]}}</td><td>${{escHtml(ev)}}</td><td>${{escHtml(s.phases[idx] || "-")}}</td><td>${{s.cwnds[idx]}} (${{(s.cwnds[idx]/1400).toFixed(1)}})</td><td>${{s.ssthreshs[idx]}}</td><td>${{s.rtt_us[idx]}}</td><td>${{s.kbps[idx]}}</td></tr>`);
      }}
    }});
  }});
  document.getElementById("evBody").innerHTML = rows.join("");
}}

const canvas = document.getElementById("chart");
const tip = document.getElementById("tooltip");
canvas.addEventListener("wheel", e => {{
  e.preventDefault();
  const rect = canvas.getBoundingClientRect();
  const frac = Math.min(1, Math.max(0, (e.clientX - rect.left - 72) / Math.max(1, rect.width - 92)));
  const span = zoom.x1 - zoom.x0;
  const factor = e.deltaY < 0 ? 0.78 : 1.28;
  const newSpan = Math.min(1, Math.max(0.03, span * factor));
  const center = zoom.x0 + frac * span;
  zoom.x0 = Math.max(0, center - frac * newSpan);
  zoom.x1 = Math.min(1, zoom.x0 + newSpan);
  if (zoom.x1 - zoom.x0 < newSpan) zoom.x0 = Math.max(0, zoom.x1 - newSpan);
  draw();
}});
canvas.addEventListener("mousedown", e => {{ dragStart = {{ x: e.clientX, x0: zoom.x0, x1: zoom.x1 }}; }});
window.addEventListener("mouseup", () => {{ dragStart = null; }});
canvas.addEventListener("mousemove", e => {{
  const rect = canvas.getBoundingClientRect();
  const PW = Math.max(1, rect.width - 92);
  if (dragStart) {{
    const dxFrac = ((e.clientX - dragStart.x) / PW) * (dragStart.x1 - dragStart.x0);
    let nx0 = dragStart.x0 - dxFrac, nx1 = dragStart.x1 - dxFrac;
    if (nx0 < 0) {{ nx1 -= nx0; nx0 = 0; }}
    if (nx1 > 1) {{ nx0 -= (nx1 - 1); nx1 = 1; }}
    zoom.x0 = Math.max(0, nx0); zoom.x1 = Math.min(1, nx1);
    draw(); return;
  }}
  const frac = (e.clientX - rect.left - 72) / PW;
  if (frac < 0 || frac > 1) {{ hoverFrac = null; tip.style.display = "none"; draw(); return; }}
  hoverFrac = frac; draw();
  let maxX = 1;
  SERIES.forEach((s, i) => {{ if (visible[i]) {{ const xs = getXArr(s); if (xs.length) maxX = Math.max(maxX, xs[xs.length - 1]); }} }});
  const targetX = (zoom.x0 + frac * (zoom.x1 - zoom.x0)) * maxX;
  const lines = SERIES.map((s, i) => {{
    if (!visible[i]) return "";
    const xs = getXArr(s);
    let best = 0, bestD = 1e18;
    xs.forEach((x, idx) => {{ const d = Math.abs(x - targetX); if (d < bestD) {{ bestD = d; best = idx; }} }});
    return `<div style="margin-top:4px;border-top:1px solid #334155;padding-top:3px"><b style="color:${{escHtml(s.color)}}">${{escHtml(s.label)}}</b> (${{escHtml(s.events[best])}})<br>cwnd=${{s.cwnds[best]}}B (${{(s.cwnds[best]/1400).toFixed(1)}} MSS), ssth=${{s.ssthreshs[best]}}<br>RTT=${{s.rtt_us[best]}}us, Rate=${{s.kbps[best]}}KB/s, Phase=${{escHtml(s.phases[best] || "-")}}</div>`;
  }}).join("");
  tip.innerHTML = `<b>X = ${{targetX.toFixed(2)}}</b>` + lines;
  tip.style.display = "block";
  tip.style.left = Math.min(window.innerWidth - 310, e.clientX + 14) + "px";
  tip.style.top = Math.min(window.innerHeight - 180, e.clientY + 14) + "px";
}});
canvas.addEventListener("mouseleave", () => {{ hoverFrac = null; tip.style.display = "none"; draw(); }});
document.getElementById("btnReset").onclick = () => {{ zoom = {{ x0: 0, x1: 1 }}; draw(); }};
["chkSsthresh", "chkPhases", "xMode", "subMetric"].forEach(id => document.getElementById(id).onchange = draw);
document.getElementById("evFilter").onchange = renderTable;
window.addEventListener("resize", draw);

renderCards();
renderTable();
draw();
</script>
</body>
</html>
"""

    out_path = Path(output_html)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html_doc, encoding="utf-8")
    print(f"Saved interactive HTML report: {output_html}")


def _pick_cell_color(raw, row_stride, x0, y0, x1, y1):
    # Uu tien net ve co mau sac cao (cwnd/ssthresh/marker/cot) va net dam
    # de khi thu nho ve do phan giai terminal khong bi lu mo tren nen trang.
    best_score = -1
    best_rgb = (255, 255, 255)
    for y in range(y0, y1):
        base = y * row_stride + x0 * 3
        end = y * row_stride + x1 * 3
        for pos in range(base, end, 3):
            r = raw[pos]
            g = raw[pos + 1]
            b = raw[pos + 2]
            hi = r if r >= g and r >= b else (g if g >= b else b)
            lo = r if r <= g and r <= b else (g if g <= b else b)
            score = (hi - lo) * 3 + (765 - (r + g + b))
            if score > best_score:
                best_score = score
                best_rgb = (r, g, b)
    return best_rgb


def image_to_ansi(img_or_path, width=0, preserve_chart=True):
    from PIL import Image

    if isinstance(img_or_path, Image.Image):
        img = img_or_path.convert("RGB")
    else:
        with Image.open(img_or_path) as opened:
            img = opened.convert("RGB")

    src_w, src_h = img.size
    if width and width > 0:
        out_w = max(20, width)
    else:
        cols = shutil.get_terminal_size((100, 30)).columns
        if not sys.stdout.isatty():
            cols = 96
        out_w = max(60, min(cols - 2, 108))

    out_h = max(2, int(round(src_h * (out_w / src_w))))
    if out_h % 2 != 0:
        out_h += 1

    if preserve_chart and src_w >= out_w and src_h >= out_h:
        raw = img.tobytes()
        row_stride = src_w * 3
        grid = []
        for ty in range(out_h):
            y0 = (ty * src_h) // out_h
            y1 = max(y0 + 1, ((ty + 1) * src_h) // out_h)
            row = []
            for tx in range(out_w):
                x0 = (tx * src_w) // out_w
                x1 = max(x0 + 1, ((tx + 1) * src_w) // out_w)
                row.append(_pick_cell_color(raw, row_stride, x0, y0, x1, y1))
            grid.append(row)
    else:
        resized = img.resize((out_w, out_h), Image.Resampling.LANCZOS)
        raw = resized.tobytes()
        grid = [
            [
                (
                    raw[(ty * out_w + tx) * 3],
                    raw[(ty * out_w + tx) * 3 + 1],
                    raw[(ty * out_w + tx) * 3 + 2],
                )
                for tx in range(out_w)
            ]
            for ty in range(out_h)
        ]

    lines = []
    for ty in range(0, out_h, 2):
        top_row = grid[ty]
        bot_row = grid[ty + 1]
        parts = []
        for tx in range(out_w):
            r1, g1, b1 = top_row[tx]
            r2, g2, b2 = bot_row[tx]
            parts.append(f"\033[38;2;{r1};{g1};{b1};48;2;{r2};{g2};{b2}m\u2580")
        parts.append("\033[0m")
        lines.append("".join(parts))
    return "\n".join(lines)


def open_image_viewer(img_path):
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    abs_path = str(Path(img_path).resolve())
    for viewer in ("xdg-open", "eog", "gio", "feh", "display"):
        exe = shutil.which(viewer)
        if not exe:
            continue
        cmd = [exe, "open", abs_path] if viewer == "gio" else [exe, abs_path]
        try:
            subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            time.sleep(0.15)
            return True
        except OSError:
            continue
    return False


def display_in_terminal(img_or_path, caption=None, width=0):
    try:
        rendered = image_to_ansi(img_or_path, width=width)
    except ImportError:
        print("(Thieu Pillow nen khong the in anh ra terminal)")
        return
    except Exception as exc:
        print(f"(Khong the in anh '{img_or_path}' ra terminal: {exc})")
        return

    if caption:
        print(f"\n--- {caption} ---")
    elif isinstance(img_or_path, (str, Path)):
        print(f"\n--- {Path(img_or_path).name} ---")
    print(rendered)


def plot_cwnd(
    data,
    output_png,
    output_svg=None,
    title=None,
    show_gui=True,
    show_terminal=False,
    term_width=0,
):
    if title is None:
        title = (
            "Google BBR Congestion Control (Phase-Shaded)"
            if data.get("is_bbr")
            else "TCP Reno Congestion Control (RFC 5681)"
        )

    Path(output_png).parent.mkdir(parents=True, exist_ok=True)
    if output_svg:
        Path(output_svg).parent.mkdir(parents=True, exist_ok=True)

    _render_png(data, output_png, title)
    if output_svg:
        _render_svg(data, output_svg, title)

    if show_gui:
        open_image_viewer(output_png)

    if show_terminal:
        display_in_terminal(output_png, caption=f"{title} ({output_png})", width=term_width)
        max_y = max(max(data["cwnds"]), max(data["ssthreshs"]), 65535)
        max_y = int(((max_y + 4999) // 5000) * 5000)
        print(
            f"  [Truc Y: 0..{max_y} B | Truc X: 0..{len(data['cwnds']) - 1} events | "
            f"Xanh duong=cwnd  Cam=ssthresh  Do=FastRetx({len(data['fr_indices'])})  Tim=RTO({len(data['to_indices'])})]"
        )


def _read_live_trace(args):
    if args.url:
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(args.url, timeout=1.5) as resp:
                raw = resp.read().decode("utf-8", errors="ignore")
            return parse_json_events(raw)
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            return None
    return parse_log(args.input, fail_on_empty=False)


def watch_live(args):
    # Che do theo doi & cap nhat do thi lien tuc khi benchmark dang chay
    started = time.monotonic()
    last_count = -1
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_png = out_path.with_name(f".{out_path.name}.tmp.png")
    print(f"[LIVE] Dang theo doi telemetry tu '{args.url or args.input}' (chu ky {args.interval}s)...")
    try:
        while True:
            data = _read_live_trace(args)
            if data and len(data["cwnds"]) != last_count:
                last_count = len(data["cwnds"])
                plot_cwnd(
                    data,
                    str(tmp_png),
                    title=args.title or f"Live {data['cc_algo']} cwnd ({last_count} events)",
                    show_gui=False,
                    show_terminal=False,
                )
                tmp_png.replace(out_path)
                if args.html:
                    write_interactive_html([(data["cc_algo"], data)], args.html, title=args.title or "Live TCP Report")
                if args.terminal:
                    if sys.stdout.isatty():
                        sys.stdout.write("\033[H\033[2J")
                    display_in_terminal(
                        str(out_path),
                        caption=f"LIVE {data['cc_algo']} | events={last_count} | cwnd={data['cwnds'][-1]}B | avg={data['avg_kbps']:.0f}KB/s",
                        width=args.width,
                    )
            if args.duration > 0 and (time.monotonic() - started) >= args.duration:
                break
            time.sleep(max(0.2, args.interval))
    except KeyboardInterrupt:
        print("\n[LIVE] Dung theo doi.")
    return 0


def _load_compare_series(specs):
    series = []
    for spec in specs:
        if ":" in spec:
            label, path = spec.split(":", 1)
        else:
            path = spec
            label = Path(path).stem
        cc_hint = (
            "BBR" if "BBR" in label.upper()
            else ("Basic" if "BASIC" in label.upper()
                  else ("Reno" if "RENO" in label.upper() else None))
        )
        trace = parse_log(path, cc_hint=cc_hint)
        if trace is not None:
            series.append((label, trace))
    return series


def main():
    parser = argparse.ArgumentParser(description="Ve do thi bien thien cwnd TCP Basic / Reno / Google BBR")
    parser.add_argument("-i", "--input", default=None, help="File trace log/JSON dau vao")
    parser.add_argument(
        "-o",
        "--output",
        default=str(DEFAULT_OUTPUT_PNG),
        help="File PNG dau ra (mac dinh: artifacts/cwnd_plot.png)",
    )
    parser.add_argument("--svg", default=None, help="File SVG dau ra (tuy chon)")
    parser.add_argument("--html", default=None, help="Xuat bao cao HTML tuong tac doc lap")
    parser.add_argument("--compare", nargs="+", metavar="LABEL:PATH", help="Chong nhieu file trace (vd: Basic:a.log Reno:b.log BBR:c.log)")
    parser.add_argument("--align", choices=("auto", "time", "progress"), default="auto", help="Can truc X khi --compare")
    parser.add_argument("--title", default=None, help="Tieu de bieu do")
    parser.add_argument("--show", nargs="+", metavar="PNG", help="Mo cua so xem anh cho cac file PNG")
    parser.add_argument("--no-open", action="store_true", help="Khong tu dong mo cua so xem anh")
    parser.add_argument("--terminal", action="store_true", help="In anh ANSI TrueColor trong terminal")
    parser.add_argument("--width", type=int, default=0, help="Chieu rong ANSI terminal (0 = tu dong)")
    parser.add_argument("--live", "--watch", dest="live", action="store_true", help="Cap nhat do thi theo thoi gian thuc")
    parser.add_argument("--url", default=None, help="URL JSON su kien (tuy chon) dung voi --live")
    parser.add_argument("--interval", type=float, default=0.5, help="Chu ky cap nhat --live (giay)")
    parser.add_argument("--duration", type=float, default=0.0, help="Thoi luong chay --live (0 = vo han den Ctrl-C)")

    args = parser.parse_args()

    if args.show:
        for path in args.show:
            if not Path(path).exists():
                print(f"Error: file '{path}' khong ton tai")
                return 1
            if args.terminal:
                display_in_terminal(path, caption=path, width=args.width)
            elif not args.no_open:
                open_image_viewer(path)
        return 0

    if args.live:
        if not args.url and not args.input:
            parser.error("--live can truyen -i/--input <file> hoac --url <endpoint>")
        return watch_live(args)

    if args.compare:
        series_list = _load_compare_series(args.compare)
        if not series_list:
            return 1
        plot_comparison(
            series_list,
            args.output,
            title=args.title or "So sanh da thuat toan: TCP Basic vs Reno vs Google BBR",
            align=args.align,
            show_gui=not args.no_open,
            show_terminal=args.terminal,
            term_width=args.width,
        )
        if args.html:
            write_interactive_html(series_list, args.html, title=args.title or "TCP Congestion Control Comparison")
        return 0

    if not args.input:
        parser.error("can truyen -i/--input <file> (hoac dung --compare / --show / --live)")

    data = parse_log(args.input)
    if data is None:
        return 1
    plot_cwnd(
        data,
        args.output,
        args.svg,
        args.title,
        show_gui=not args.no_open,
        show_terminal=args.terminal,
        term_width=args.width,
    )
    if args.html:
        write_interactive_html([(data["cc_algo"], data)], args.html, title=args.title or f"{data['cc_algo']} Interactive cwnd Report")
    return 0


if __name__ == "__main__":
    sys.exit(main())
