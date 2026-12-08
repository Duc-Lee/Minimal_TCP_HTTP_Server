"""Kernel TCP event ring (SYS_tcpevents), 11-state FSM counts & plot_cwnd integration test."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from scripts.plot_cwnd import (
    open_image_viewer,
    parse_json_events,
    parse_log,
    plot_comparison,
    plot_cwnd,
    write_interactive_html,
)
from tests.common.http import curl_download, run_memaudit
from tests.common.qemu import (
    ARTIFACTS_DIR,
    LARGEFILE_SIZE,
    PROJECT_ROOT,
    QemuSession,
    get_rst_port,
    make_arg_parser,
)


def run_trace_transfer(
    qemu: QemuSession,
    url: str,
    cc_id: int,
    loss_rate: int,
    download_path: Path,
    trace_path: Path,
    timeout: int = 55,
) -> tuple[bool, float, float, int]:
    qemu.run_cmd(f"setcc {cc_id}", until=r"cc|Basic|Reno|BBR|set", timeout=5.0)
    qemu.run_cmd(f"setloss {loss_rate}", until=r"set loss rate", timeout=5.0)
    time.sleep(0.3)

    start_pos = qemu.log_pos()
    code, size, elapsed, rc = curl_download(url, dest_path=download_path, timeout=timeout)
    time.sleep(0.3)
    trace_path.write_text(qemu.read_log()[start_pos:], encoding="utf-8")

    ok = rc == 0 and code == "200" and size == LARGEFILE_SIZE
    kbps = (LARGEFILE_SIZE / 1024.0 / elapsed) if (ok and elapsed > 0) else 0.0
    return ok, elapsed, kbps, size


def main() -> int:
    parser = make_arg_parser("Verify SYS_tcpevents ring buffer, FSM counts & plot_cwnd smoke test")
    parser.add_argument("--full", action="store_true", help="Include Basic baseline and save artifacts")
    parser.add_argument("--save", action="store_true", help="Save PNG/HTML/JSON outputs to artifacts/event_ring/")
    parser.add_argument("--output-dir", type=Path, default=None, help="Custom directory for saved artifacts")
    parser.add_argument("--no-open", action="store_true", help="Do not open GUI windows")
    args = parser.parse_args()

    rst_port = get_rst_port(args)
    save_outputs = args.save or args.full or (args.output_dir is not None)
    url = f"http://{args.host}:{args.port}/largefile.bin"

    with QemuSession(port=args.port, rst_port=rst_port, boot_cmd=None) as qemu:
        assert qemu.work_dir is not None
        if args.output_dir is not None:
            output_dir = args.output_dir
        elif save_outputs:
            output_dir = ARTIFACTS_DIR / "event_ring"
        else:
            output_dir = qemu.work_dir / "plots"
        output_dir.mkdir(parents=True, exist_ok=True)

        download_path = qemu.work_dir / "download.bin"
        reno_trace = qemu.work_dir / "reno_loss10.log"
        bbr_trace = qemu.work_dir / "bbr_loss10.log"
        basic_trace = qemu.work_dir / "basic_loss10.log"
        snapshot_path = output_dir / "tcpevents_snapshot.json"

        # 1. Kernel event ring & FSM selftest
        print("  netstat -E selftest:", end=" ", flush=True)
        selftest_out = qemu.run_cmd("netstat -E", until=r"netstat -E:\s+(PASS|FAIL)", timeout=10.0)
        assert "netstat -E: PASS" in selftest_out, f"netstat -E failed:\n{selftest_out[-800:]}"
        print("ok")

        qemu.run_cmd("httpd &", until=r"httpd:\s+port", timeout=8.0, settle=0.2)

        # 2. Capture 1 MB transfers at 10% loss
        if args.full:
            basic_ok, basic_sec, basic_kbps, basic_bytes = run_trace_transfer(
                qemu, url, 2, 10, download_path, basic_trace, timeout=20
            )
            print(f"  basic (10% loss): ok={basic_ok} t={basic_sec:.2f}s size={basic_bytes}B bw={basic_kbps:.1f} KB/s")

        reno_ok, reno_sec, reno_kbps, reno_bytes = run_trace_transfer(
            qemu, url, 0, 10, download_path, reno_trace, timeout=45
        )
        print(f"  reno  (10% loss): ok={reno_ok} t={reno_sec:.2f}s size={reno_bytes}B bw={reno_kbps:.1f} KB/s")
        assert reno_ok, "Reno did not complete 1 MB download at 10% loss"

        bbr_ok, bbr_sec, bbr_kbps, bbr_bytes = run_trace_transfer(
            qemu, url, 1, 10, download_path, bbr_trace, timeout=35
        )
        print(f"  bbr   (10% loss): ok={bbr_ok} t={bbr_sec:.2f}s size={bbr_bytes}B bw={bbr_kbps:.1f} KB/s")
        assert bbr_ok, "BBR did not complete 1 MB download at 10% loss"

        # 3. Dump kernel event ring via netstat -e 256 -j
        print("  event ring JSON & FSM invariants:", end=" ", flush=True)
        ring_output = qemu.run_cmd(
            "netstat -e 256 -j",
            until=r'\{"total_events":[^\r\n]+\]\}[\r\n]',
            timeout=35.0,
        )
        json_match = re.search(r'(\{"total_events":[^\r\n]+\]\}[\r\n])', ring_output)
        assert json_match, f"incomplete JSON from netstat -e -j:\n{ring_output[-1000:]}"

        snapshot = json.loads(json_match.group(1).strip())
        snapshot_path.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")

        events = snapshot.get("events", [])
        fsm = snapshot.get("fsm", [])
        zombie = snapshot.get("zombie", -1)
        assert len(fsm) == 11 and (sum(fsm) + zombie) == 32, f"FSM pool mismatch: fsm={fsm}, zombie={zombie}"
        assert zombie == 0 and fsm[1] >= 1, f"unexpected FSM state: fsm={fsm}, zombie={zombie}"
        assert len(events) >= 128, f"expected >= 128 ring events, got {len(events)}"

        parsed_ring = parse_json_events(snapshot)
        assert parsed_ring and max(parsed_ring["rtt_us"]) > 0 and max(parsed_ring["kbps"]) > 0, (
            "event ring missing valid rtt_us or delivery_kbps"
        )
        bbr_phases = sorted({str(ev["phase"]) for ev in events if ev.get("cc") == "BBR" and ev.get("phase")})
        print(f"ok (events={len(events)}/{snapshot['total_events']}, phases={bbr_phases})")

        # 4. Zero-leak audit
        qemu.run_cmd("setloss 0", until=r"set loss rate", timeout=5.0)
        audit_ok, audit_data, audit_raw = run_memaudit(qemu, wait_sec=10, flush=True)
        assert audit_ok, f"memaudit failed ({audit_data}):\n{audit_raw}"
        qemu.assert_clean_console()

        # 5. Plot & interactive HTML smoke verification
        print("  plot_cwnd & interactive HTML smoke:", end=" ", flush=True)
        show_gui = save_outputs and (not args.no_open)
        reno_data = parse_log(str(reno_trace), cc_hint="Reno")
        bbr_data = parse_log(str(bbr_trace), cc_hint="BBR")

        series: list[tuple[str, Any]] = []
        if args.full and basic_trace.exists():
            basic_data = parse_log(str(basic_trace), fail_on_empty=False, cc_hint="Basic")
            if basic_data:
                series.append(("Basic (Fixed 16 MSS)", basic_data))
        series.append(("TCP Reno (RFC 5681)", reno_data))
        series.append(("Google BBR (4-Phase)", bbr_data))

        reno_png = output_dir / "cwnd_reno_loss10.png"
        bbr_png = output_dir / "cwnd_bbr_phases_loss10.png"
        compare_png = output_dir / "cwnd_compare_loss10.png"
        html_path = output_dir / "visual_report.html"
        live_png = qemu.work_dir / "live_smoke.png"

        plot_cwnd(reno_data, str(reno_png), title="TCP Reno cwnd (10% Loss)", show_gui=False, show_terminal=False)
        plot_cwnd(bbr_data, str(bbr_png), title="Google BBR Phases (10% Loss)", show_gui=show_gui, show_terminal=False)
        plot_comparison(series, str(compare_png), title="Reno vs Google BBR (10% Loss)", align="time", show_gui=show_gui, show_terminal=False)
        write_interactive_html(series, str(html_path), title="xv6-riscv TCP Telemetry Report")
        if show_gui:
            open_image_viewer(str(html_path))

        live_proc = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "scripts" / "plot_cwnd.py"),
                "--live", "--interval", "0.3", "--duration", "0.6",
                "-i", str(snapshot_path), "-o", str(live_png), "--no-open",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=15,
        )
        assert live_proc.returncode == 0 and live_png.exists(), f"plot_cwnd --live failed: {live_proc.stderr}"

        for artifact in (reno_png, bbr_png, compare_png, live_png, html_path):
            assert artifact.exists() and artifact.stat().st_size >= 1024, f"invalid artifact: {artifact}"

        html_text = html_path.read_text(encoding="utf-8")
        assert "SERIES =" in html_text and '<canvas id="chart">' in html_text
        print("ok")

    print("PASS: telemetry/test_event_ring")
    return 0


if __name__ == "__main__":
    sys.exit(main())
