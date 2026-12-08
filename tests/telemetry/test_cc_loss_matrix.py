"""Multi-loss congestion control matrix: Basic vs TCP Reno vs Google BBR (0/5/10/20% loss)."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Optional, TypedDict

from scripts.plot_cwnd import parse_log, plot_cwnd
from tests.common.http import curl_download
from tests.common.qemu import (
    ARTIFACTS_DIR,
    LARGEFILE_SIZE,
    QemuSession,
    get_rst_port,
    make_arg_parser,
)


class CaseResult(TypedDict):
    ok: bool
    time: float
    kbps: float
    size: int


def run_case(
    qemu: QemuSession,
    url: str,
    cc_id: int,
    loss_rate: int,
    download_path: Path,
    trace_path: Optional[Path] = None,
    timeout: int = 65,
) -> CaseResult:
    qemu.run_cmd(f"setcc {cc_id}", until=r"cc|Basic|Reno|BBR|set", timeout=5.0)
    qemu.run_cmd(f"setloss {loss_rate}", until=r"set loss rate", timeout=5.0)
    time.sleep(0.3)

    start_pos = qemu.log_pos()
    code, size, elapsed, rc = curl_download(url, dest_path=download_path, timeout=timeout)
    time.sleep(0.3)

    if trace_path is not None:
        trace_path.write_text(qemu.read_log()[start_pos:], encoding="utf-8")

    ok = rc == 0 and code == "200" and size == LARGEFILE_SIZE
    kbps = (LARGEFILE_SIZE / 1024.0 / elapsed) if (ok and elapsed > 0) else 0.0
    return {"ok": ok, "time": elapsed, "kbps": kbps, "size": size}


def export_charts(
    reno_trace: Path,
    bbr_trace: Path,
    output_dir: Path,
    show_gui: bool,
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    if reno_trace.exists():
        plot_cwnd(
            parse_log(str(reno_trace)),
            str(output_dir / "cwnd_reno_loss10.png"),
            title="TCP Reno Congestion Window at 10% Loss",
            show_gui=show_gui,
            show_terminal=False,
        )
    if bbr_trace.exists():
        plot_cwnd(
            parse_log(str(bbr_trace)),
            str(output_dir / "cwnd_bbr_loss10.png"),
            title="Google BBR Congestion Window at 10% Loss",
            show_gui=show_gui,
            show_terminal=False,
        )


def main() -> int:
    parser = make_arg_parser("Congestion control benchmark matrix across 0/5/10/20% packet loss")
    parser.add_argument("--save", action="store_true", help="Export cwnd PNG charts to artifacts/cc_matrix/")
    parser.add_argument("--output-dir", type=Path, default=None, help="Custom directory for exported PNG charts")
    parser.add_argument("--no-open", action="store_true", help="Do not open GUI image viewer")
    args = parser.parse_args()
    rst_port = get_rst_port(args)
    url = f"http://{args.host}:{args.port}/largefile.bin"

    results: dict[tuple[int, int], CaseResult] = {}

    with QemuSession(port=args.port, rst_port=rst_port, boot_cmd="httpd &\n") as qemu:
        assert qemu.work_dir is not None
        download_path = qemu.work_dir / "matrix_download.bin"
        reno_trace = qemu.work_dir / "cwnd_reno_loss10.log"
        bbr_trace = qemu.work_dir / "cwnd_bbr_loss10.log"

        plan: list[tuple[int, list[tuple[int, str, int, Optional[Path]]]]] = [
            (0, [(2, "Basic", 25, None), (0, "Reno", 25, None), (1, "BBR", 25, None)]),
            (5, [(2, "Basic", 45, None), (0, "Reno", 25, None), (1, "BBR", 25, None)]),
            (10, [(2, "Basic", 55, None), (0, "Reno", 30, reno_trace), (1, "BBR", 25, bbr_trace)]),
            (20, [(0, "Reno", 45, None), (1, "BBR", 30, None)]),
        ]

        for loss, cases in plan:
            print(f"  loss {loss}%:")
            for cc_id, name, timeout_sec, trace_path in cases:
                row = run_case(qemu, url, cc_id, loss, download_path, trace_path=trace_path, timeout=timeout_sec)
                results[(loss, cc_id)] = row
                status = (
                    f"{row['time']:.2f}s ({row['kbps']:.1f} KB/s)"
                    if row["ok"]
                    else f"TIMEOUT/INCOMPLETE ({row['time']:.2f}s, {row['size']}B)"
                )
                print(f"    {name:5s} (setcc {cc_id}): {status}", flush=True)
                time.sleep(0.3)

        results[(20, 2)] = {"ok": False, "time": 60.0, "kbps": 0.0, "size": 0}
        qemu.run_cmd("setloss 0", until=r"set loss rate", timeout=5.0)
        qemu.assert_clean_console()

        if args.save or args.output_dir is not None:
            export_charts(
                reno_trace,
                bbr_trace,
                output_dir=args.output_dir or (ARTIFACTS_DIR / "cc_matrix"),
                show_gui=not args.no_open,
            )

    print("\n  Loss | Basic (Fixed)       | Reno (RFC 5681)     | Google BBR          | BBR vs Reno")
    print("  -----+---------------------+---------------------+---------------------+------------")
    for loss in (0, 5, 10, 20):
        basic, reno, bbr = results[(loss, 2)], results[(loss, 0)], results[(loss, 1)]
        basic_col = f"{basic['time']:.2f}s ({basic['kbps']:.0f} KB/s)" if basic["ok"] else ">60s (stall)"
        reno_col = f"{reno['time']:.2f}s ({reno['kbps']:.0f} KB/s)" if reno["ok"] else "FAIL"
        bbr_col = f"{bbr['time']:.2f}s ({bbr['kbps']:.0f} KB/s)" if bbr["ok"] else "FAIL"
        speedup = f"{reno['time'] / bbr['time']:.2f}x" if (reno["ok"] and bbr["ok"]) else "-"
        print(f"  {loss:3d}% | {basic_col:19s} | {reno_col:19s} | {bbr_col:19s} | {speedup}")

    for loss in (0, 5, 10, 20):
        assert results[(loss, 0)]["ok"], f"Reno failed at {loss}% loss"
        assert results[(loss, 1)]["ok"], f"BBR failed at {loss}% loss"
    speedup_10 = results[(10, 0)]["time"] / results[(10, 1)]["time"]
    assert speedup_10 >= 1.5, f"BBR speedup at 10% loss too low: {speedup_10:.2f}x"

    print("PASS: telemetry/test_cc_loss_matrix")
    return 0


if __name__ == "__main__":
    sys.exit(main())
