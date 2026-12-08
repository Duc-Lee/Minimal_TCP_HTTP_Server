"""TCP congestion control comparison: Reno vs Google BBR on 1 MB @ 10% packet loss."""

from __future__ import annotations

import sys
import time
from pathlib import Path

from tests.common.http import curl_download
from tests.common.qemu import (
    LARGEFILE_SIZE,
    QemuSession,
    get_rst_port,
    make_arg_parser,
)


def run_cc_trials(
    qemu: QemuSession,
    url: str,
    cc_id: int,
    dest_path: Path,
    trials: int = 3,
) -> list[float]:
    qemu.run_cmd(f"setcc {cc_id}", until=r"cc|Reno|BBR|Basic|set", timeout=5.0)
    qemu.run_cmd("setloss 10", until=r"set loss rate", timeout=5.0)
    time.sleep(0.3)

    durations: list[float] = []
    for idx in range(trials):
        code, size, elapsed, rc = curl_download(url, dest_path=dest_path, timeout=60)
        assert rc == 0 and code == "200" and size == LARGEFILE_SIZE, (
            f"cc={cc_id} trial {idx + 1} failed: rc={rc}, code={code}, size={size}"
        )
        durations.append(elapsed)
        time.sleep(0.4)
    return durations


def main() -> int:
    parser = make_arg_parser("Compare TCP Reno vs Google BBR at 10% packet loss")
    parser.add_argument("--trials", type=int, default=3, help="Trials per algorithm")
    args = parser.parse_args()
    rst_port = get_rst_port(args)
    url = f"http://{args.host}:{args.port}/largefile.bin"

    with QemuSession(port=args.port, rst_port=rst_port, boot_cmd="httpd &\n") as qemu:
        assert qemu.work_dir is not None

        reno_times = run_cc_trials(qemu, url, 0, qemu.work_dir / "reno.bin", trials=args.trials)
        reno_avg = sum(reno_times) / len(reno_times)
        reno_kbps = LARGEFILE_SIZE / (1024.0 * reno_avg)
        print(
            f"  reno (10% loss): avg={reno_avg:.2f}s ({reno_kbps:.1f} KB/s) "
            f"[{', '.join(f'{t:.2f}s' for t in reno_times)}]"
        )

        bbr_times = run_cc_trials(qemu, url, 1, qemu.work_dir / "bbr.bin", trials=args.trials)
        bbr_avg = sum(bbr_times) / len(bbr_times)
        bbr_kbps = LARGEFILE_SIZE / (1024.0 * bbr_avg)
        print(
            f"  bbr  (10% loss): avg={bbr_avg:.2f}s ({bbr_kbps:.1f} KB/s) "
            f"[{', '.join(f'{t:.2f}s' for t in bbr_times)}]"
        )

        qemu.run_cmd("setloss 0", until=r"set loss rate", timeout=5.0)
        qemu.assert_clean_console()

    speedup = reno_avg / bbr_avg if bbr_avg > 0 else 0.0
    print(f"  speedup: {speedup:.2f}x")
    assert speedup >= 1.5, f"expected BBR speedup >= 1.5x, got {speedup:.2f}x"
    print("PASS: tcp/test_bbr_vs_reno")
    return 0


if __name__ == "__main__":
    sys.exit(main())
