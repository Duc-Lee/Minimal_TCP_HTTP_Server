"""L2/L3 mbuf pool telemetry: JSON audit, 300ms NETAUDIT_FAST overhead, dynamic loss & ANSI watchdog."""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from tests.common.http import curl_download, sha256_file
from tests.common.qemu import (
    ARTIFACTS_DIR,
    LARGEFILE_PATH,
    LARGEFILE_SIZE,
    QemuSession,
    README_PATH,
    get_rst_port,
    make_arg_parser,
)


def extract_json_samples(text: str) -> list[dict[str, Any]]:
    samples: list[dict[str, Any]] = []
    for raw in text.splitlines():
        line = raw.strip()
        start = line.find('{"ts_us":')
        if start < 0:
            continue
        candidate = line[start:]
        end = candidate.rfind("}}")
        if end < 0:
            continue
        try:
            sample = json.loads(candidate[: end + 2])
            if all(key in sample for key in ("mem", "nic", "arp", "tcp")):
                samples.append(sample)
        except json.JSONDecodeError:
            continue
    return samples


def save_telemetry_plot(samples: list[dict[str, Any]], png_path: Path) -> bool:
    if len(samples) < 2:
        return False
    try:
        matplotlib = importlib.import_module("matplotlib")
        matplotlib.use("Agg")
        plt = importlib.import_module("matplotlib.pyplot")
    except Exception:
        return False

    start_us = samples[0]["ts_us"]
    times_sec = [(sample["ts_us"] - start_us) / 1e6 for sample in samples]
    free = [sample["mem"]["free"] for sample in samples]
    min_free = [sample["mem"]["min_free"] for sample in samples]
    tx_rtx = [sample["mem"]["tx"] + sample["mem"]["rtx"] for sample in samples]
    rx_ring = [sample["mem"]["rx"] for sample in samples]
    tx_kbps = [sample["nic"]["tx_kbps"] for sample in samples]
    drop_sim = [sample["nic"]["tx_drop_sim"] for sample in samples]

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(11, 7.0), sharex=True)
    fig.suptitle("512 mbuf Pool & E1000 L2/L3 Telemetry (setloss 0% -> 10% -> 20% -> 0%)", fontsize=12)
    ax1.plot(times_sec, free, label="mbuf_free", color="#2e7d32", linewidth=2.0)
    ax1.plot(times_sec, min_free, label="min_free", color="#6a1b9a", linestyle="--")
    ax1.plot(times_sec, tx_rtx, label="TX + RTX", color="#d84315")
    ax1.plot(times_sec, rx_ring, label="RX Ring (32)", color="#0277bd", linestyle=":")
    ax1.set_ylabel("mbuf Buffers")
    ax1.set_ylim(-10, 520)
    ax1.grid(True, linestyle="--", alpha=0.35)
    ax1.legend(loc="center right", fontsize=8.5)

    ax2.plot(times_sec, tx_kbps, label="TX KB/s", color="#1565c0", linewidth=1.8)
    ax2.set_ylabel("TX Throughput (KB/s)", color="#1565c0")
    ax2.set_xlabel("Elapsed Time (s)")
    ax2.grid(True, linestyle="--", alpha=0.35)
    ax2_right = ax2.twinx()
    ax2_right.plot(times_sec, drop_sim, label="tx_drop_sim", color="#c62828", linestyle="--")
    ax2_right.set_ylabel("Simulated Drops", color="#c62828")

    png_path.parent.mkdir(parents=True, exist_ok=True)
    plt.tight_layout()
    plt.savefig(png_path, dpi=150)
    plt.close(fig)
    return True


def main() -> int:
    parser = make_arg_parser("Verify L2/L3 mbuf telemetry, NETAUDIT_FAST overhead & ANSI watchdog")
    parser.add_argument("--conns", type=int, default=8, help="Concurrent connections at 20%% loss")
    parser.add_argument("--save", action="store_true", help="Save JSON/PNG telemetry outputs to artifacts/mbuf_audit/")
    parser.add_argument("--output-dir", type=Path, default=None, help="Custom directory for saved telemetry outputs")
    args = parser.parse_args()

    rst_port = get_rst_port(args)
    expected_sha = sha256_file(LARGEFILE_PATH)
    readme_size = README_PATH.stat().st_size
    base_url = f"http://{args.host}:{args.port}/"

    with QemuSession(port=args.port, rst_port=rst_port, boot_cmd=None) as qemu:
        assert qemu.work_dir is not None
        download_path = qemu.work_dir / "download.bin"

        # 1. Boot JSON audit
        print("  1. boot memaudit -j:", end=" ", flush=True)
        boot_out = qemu.run_cmd("memaudit -j", until=r'"rto_backoff_delta":\d+\}\}', timeout=6.0)
        boot_samples = extract_json_samples(boot_out)
        assert boot_samples, f"no JSON returned by memaudit -j:\n{boot_out}"
        boot_sample = boot_samples[-1]
        assert (
            boot_sample["mem"]["total"] == 512
            and boot_sample["mem"]["free"] == 480
            and boot_sample["mem"]["rx"] == 32
            and boot_sample["mem"]["accounted"] == 512
            and boot_sample["mem"]["leaked"] == 0
            and boot_sample["tcp"]["zombie"] == 0
            and boot_sample["ts_us"] > 0
        ), f"unexpected boot audit: {boot_sample}"
        print(f"ok (free=480/512, ts_us={boot_sample['ts_us']})")

        qemu.run_cmd("httpd &", until=r"httpd:\s+port", timeout=8.0, settle=0.2)
        qemu.run_cmd("setcc 1", until=r"cc|BBR|set", timeout=4.0)

        # 2. 300ms NETAUDIT_FAST polling overhead KPI
        print("  2. 300ms NETAUDIT_FAST polling overhead:", end=" ", flush=True)
        qemu.run_cmd("setloss 10", until=r"set loss rate", timeout=5.0)
        code, size, elapsed_off, rc = curl_download(base_url + "largefile.bin", dest_path=download_path, timeout=45)
        assert rc == 0 and code == "200" and size == LARGEFILE_SIZE and sha256_file(download_path) == expected_sha

        qemu.send_cmd("memaudit -w -j -i 3 -n 20 > /ovh_tmp.log &")
        time.sleep(0.3)
        code, size, elapsed_on, rc = curl_download(base_url + "largefile.bin", dest_path=download_path, timeout=45)
        assert rc == 0 and code == "200" and size == LARGEFILE_SIZE and sha256_file(download_path) == expected_sha

        time.sleep(max(0.5, 6.8 - elapsed_on))
        overhead_out = qemu.run_cmd("cat /ovh_tmp.log; echo OVH_DONE", until=r"OVH_DONE", timeout=10.0)
        qemu.send_cmd("rm /ovh_tmp.log")
        overhead_samples = extract_json_samples(overhead_out)
        assert len(overhead_samples) >= 15, f"expected >= 15 overhead samples, got {len(overhead_samples)}"
        assert max(sample["nic"]["rx_nombuf"] for sample in overhead_samples) == 0, "rx_nombuf > 0 during polling"
        print(f"ok (off={elapsed_off:.2f}s, on={elapsed_on:.2f}s, samples={len(overhead_samples)}/20, rx_nombuf=0)")

        # 3. Dynamic loss stream (0% -> 10% -> 20% [8 clients] -> 0%)
        print(f"  3. dynamic loss stream (0->10->20% [{args.conns} clients]->0):", end=" ", flush=True)
        qemu.run_cmd("setloss 0", until=r"set loss rate", timeout=5.0)
        qemu.run_cmd("memaudit -f -j", until=r'"rto_backoff_delta":\d+\}\}', timeout=6.0)

        qemu.send_cmd("memaudit -w -j -i 3 -n 32 > /ts_tmp.log &")
        stream_started = time.monotonic()
        time.sleep(0.4)

        code, size, _, rc = curl_download(base_url + "largefile.bin", dest_path=download_path, timeout=30)
        assert rc == 0 and code == "200" and size == LARGEFILE_SIZE and sha256_file(download_path) == expected_sha
        time.sleep(0.5)

        qemu.run_cmd("setloss 10", until=r"set loss rate", timeout=5.0)
        code, size, _, rc = curl_download(base_url + "largefile.bin", dest_path=download_path, timeout=45)
        assert rc == 0 and code == "200" and size == LARGEFILE_SIZE and sha256_file(download_path) == expected_sha
        time.sleep(0.5)

        qemu.run_cmd("setloss 20", until=r"set loss rate", timeout=5.0)
        procs: list[tuple[subprocess.Popen[str], int]] = []
        for idx in range(args.conns):
            path, expected_size = ("largefile.bin", LARGEFILE_SIZE) if idx % 2 == 0 else ("README", readme_size)
            proc = subprocess.Popen(
                [
                    "curl", "-s", "--noproxy", "*",
                    "-o", os.devnull, "-m", "90",
                    "-w", "%{http_code} %{size_download}",
                    base_url + path,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            procs.append((proc, expected_size))
        passed_conns = 0
        for proc, expected_size in procs:
            proc_out, _ = proc.communicate()
            parts = (proc_out or "").strip().split()
            if len(parts) >= 2 and parts[0] == "200" and parts[1] == str(expected_size):
                passed_conns += 1
        assert passed_conns == args.conns, f"20% loss concurrent failed: {passed_conns}/{args.conns}"

        qemu.run_cmd("setloss 0", until=r"set loss rate", timeout=5.0)
        time.sleep(max(1.0, 11.2 - (time.monotonic() - stream_started)))

        stream_out = qemu.run_cmd("cat /ts_tmp.log; echo TS_DONE", until=r"TS_DONE", timeout=15.0)
        qemu.send_cmd("rm /ts_tmp.log")
        stream_samples = extract_json_samples(stream_out)
        assert len(stream_samples) >= 25, f"expected >= 25 time-series samples, got {len(stream_samples)}"

        losses_seen = sorted({sample["loss_rate"] for sample in stream_samples})
        assert all(level in losses_seen for level in (0, 10, 20)), f"missing loss levels: {losses_seen}"
        assert max(sample["nic"]["rx_nombuf"] for sample in stream_samples) == 0
        print(f"ok ({len(stream_samples)} samples, losses={losses_seen})")

        # 4. ANSI watchdog output verification
        print("  4. ANSI watchdog (memaudit -w -C -n 5):", end=" ", flush=True)
        qemu.run_cmd("setloss 10", until=r"set loss rate", timeout=5.0)
        bg_curl = subprocess.Popen(
            ["curl", "-s", "--noproxy", "*", "-o", os.devnull, "-m", "30", base_url + "largefile.bin"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        ansi_out = qemu.run_cmd("memaudit -w -C -n 5 -i 3", until=r"Frame 5", timeout=10.0)
        bg_curl.wait(timeout=30)
        qemu.run_cmd("setloss 0", until=r"set loss rate", timeout=5.0)

        required_tokens = [
            "\x1b[", "[memaudit -w]", "Accounted:", "Min Free:", "LEAK:",
            "FREE  ", "RX_RNG", "TX/RTX", "OOO   ", "ARP   ",
            "NIC  :", "DROP :", "L3/4 :", "TCP  :",
        ]
        missing = [token for token in required_tokens if token not in ansi_out]
        assert not missing, f"missing ANSI watchdog tokens: {missing}"
        print("ok")

        # 5. Final zero-leak + telemetry counter check
        print("  5. final zero-leak & L2/L3 counters:", end=" ", flush=True)
        final_out = qemu.run_cmd("memaudit -f -q 60 -j", until=r'"rto_backoff_delta":\d+\}\}', timeout=65.0)
        final_samples = extract_json_samples(final_out)
        assert final_samples, f"no final JSON:\n{final_out}"
        final_sample = final_samples[-1]
        assert (
            final_sample["mem"]["free"] == 480
            and final_sample["mem"]["walk"] == 480
            and final_sample["mem"]["accounted"] == 512
            and final_sample["mem"]["leaked"] == 0
            and final_sample["tcp"]["zombie"] == 0
            and final_sample["nic"]["rx_nombuf"] == 0
        ), f"final zero-leak failed: {final_sample}"
        assert (
            final_sample["nic"]["tx_bytes"] >= 5 * LARGEFILE_SIZE
            and final_sample["nic"]["rx_bytes"] > 0
            and final_sample["nic"]["tx_drop_sim"] > 0
            and final_sample["nic"]["rx_peak"] >= 1
            and final_sample["nic"]["tx_peak"] >= 1
            and final_sample["arp"]["resolve"] > 0
            and final_sample["arp"]["miss"] >= 1
        ), f"incomplete L2/L3 telemetry counters: {final_sample}"

        kernel_out = qemu.run_cmd("memaudit -k", until=r"\[memaudit\] accounted=512/512 leaked=0", timeout=6.0)
        assert "[memaudit] telemetry:" in kernel_out
        qemu.assert_clean_console()
        print("ok (free=480/512, leaked=0, zombie=0)")

        if args.save or args.output_dir is not None:
            output_dir = args.output_dir or (ARTIFACTS_DIR / "mbuf_audit")
            output_dir.mkdir(parents=True, exist_ok=True)
            (output_dir / "mbuf_telemetry_series.json").write_text(
                json.dumps(stream_samples, indent=2), encoding="utf-8"
            )
            save_telemetry_plot(stream_samples, output_dir / "mbuf_telemetry_plot.png")

    print("PASS: telemetry/test_mbuf_audit")
    return 0


if __name__ == "__main__":
    sys.exit(main())
