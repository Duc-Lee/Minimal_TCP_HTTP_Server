"""RISC-V hwclock calibration, monotonicity, 10s min_rtt selftest & live delivery_rate."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time

from tests.common.qemu import (
    LARGEFILE_SIZE,
    QemuSession,
    get_rst_port,
    make_arg_parser,
)


def main() -> int:
    args = make_arg_parser("Verify hwclock calibration, monotonicity, RTT & delivery_rate").parse_args()
    rst_port = get_rst_port(args)
    url = f"http://{args.host}:{args.port}/largefile.bin"

    with QemuSession(port=args.port, rst_port=rst_port, boot_cmd=None) as qemu:
        boot_log = qemu.read_log()
        assert "hwclock: timebase=10000000 Hz" in boot_log, "missing hwclock_init boot log"
        assert "tcp_timer: selftest 10s min_rtt window & delivery_rate OK" in boot_log, (
            "tcp_timer 10s min_rtt selftest did not pass at boot"
        )

        print("  hwclock monotonicity check:", end=" ", flush=True)
        clock_out = qemu.run_cmd("hwclock", until=r"cycle lui:\s*\d+\s*lan", timeout=10.0, settle=0.2)
        assert "time  lui: 0 lan -> OK" in clock_out, f"rdtime not monotonic:\n{clock_out}"
        assert "cycle lui: 0 lan -> OK" in clock_out, f"rdcycle not monotonic:\n{clock_out}"
        print("ok")

        qemu.run_cmd("httpd &", until=r"httpd:\s+port", timeout=8.0, settle=0.2)

        print("  live rtt_us & delivery_rate:", end=" ", flush=True)
        pos = qemu.log_pos()
        curl_proc = subprocess.Popen(
            [
                "curl", "-s", "--noproxy", "*",
                "-o", os.devnull, "-m", "30",
                "-w", "%{http_code} %{size_download} %{time_total}",
                url,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        time.sleep(0.15)
        qemu.send_cmd("hwclock rtt 3")
        qemu.send_cmd("netstat -d")

        stdout, _ = curl_proc.communicate(timeout=35)
        curl_out = (stdout or "").strip()
        fields = curl_out.split()
        assert len(fields) >= 2 and fields[0] == "200" and fields[1] == str(LARGEFILE_SIZE), (
            f"largefile download failed: {curl_out}"
        )

        qemu.run_cmd("hwclock rtt 1", timeout=5.0, settle=0.4)
        qemu.run_cmd("netstat -d", timeout=5.0, settle=0.4)
        sample_log = qemu.read_log()[pos:]

        samples = [
            (int(match.group(1)), int(match.group(2)), int(match.group(3)))
            for match in re.finditer(r"rtt_us=(\d+)\s+min_rtt_us=(\d+).*?rate=(\d+)", sample_log)
        ]
        valid_samples = [(rtt, min_rtt, rate) for (rtt, min_rtt, rate) in samples if rtt > 0 and min_rtt > 0]
        assert valid_samples, f"no valid rtt_us samples captured:\n{sample_log[-800:]}"
        for rtt_us, min_rtt_us, _ in valid_samples:
            assert min_rtt_us <= rtt_us, f"min_rtt_us ({min_rtt_us}) exceeded latest rtt_us ({rtt_us})"

        print(f"ok ({len(valid_samples)} samples, curl={curl_out})")
        qemu.assert_clean_console()

    print("PASS: tcp/test_hwclock_rate")
    return 0


if __name__ == "__main__":
    sys.exit(main())
