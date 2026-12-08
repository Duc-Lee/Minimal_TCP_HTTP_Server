"""Extreme packet-loss stress (20%/30%/50%), mid-stream client abort & zero-leak memaudit."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from tests.common.http import curl_download, run_memaudit, sha256_file
from tests.common.qemu import (
    LARGEFILE_PATH,
    LARGEFILE_SIZE,
    QemuSession,
    README_PATH,
    get_rst_port,
    make_arg_parser,
)


def audit_phase(qemu: QemuSession, label: str, wait_sec: int = 60, flush: bool = False) -> None:
    ok, parsed, raw = run_memaudit(qemu, wait_sec=wait_sec, flush=flush)
    pool = parsed.get("pool", ("?", "?", "?"))
    e1000 = parsed.get("e1000", ("?",) * 5)
    tcp = parsed.get("tcp", ("?",) * 8)
    accounted = parsed.get("accounted", ("?", "?"))
    print(
        f"  [memaudit] {label:<24s} free={pool[1]}/{pool[0]} rx={e1000[0]} "
        f"acct={accounted[0]}/{accounted[1]} conns={tcp[3]} tw={tcp[4]} "
        f"zombie={tcp[5]} drop_sim={e1000[4]} -> {parsed.get('verdict', 'MISSING')}"
    )
    assert ok, f"memaudit failed at '{label}' ({parsed}):\n{raw[-800:]}"


def run_large_loss_phase(
    qemu: QemuSession,
    base_url: str,
    loss: int,
    rounds: int,
    timeout: int,
    expected_sha: str,
    work_dir: Path,
) -> None:
    qemu.run_cmd(f"setloss {loss}", until=r"set loss rate", timeout=5.0)
    print(f"  phase loss {loss}%: largefile.bin (1 MB) x{rounds}", flush=True)
    for round_idx in range(rounds):
        dest = work_dir / f"download_loss{loss}_{round_idx}.bin"
        code, size, elapsed, rc = curl_download(base_url + "largefile.bin", dest_path=dest, timeout=timeout)
        matched = rc == 0 and code == "200" and size == LARGEFILE_SIZE and sha256_file(dest) == expected_sha
        print(f"    round {round_idx + 1}: http={code} size={size} time={elapsed:.2f}s sha256={'OK' if matched else 'MISMATCH'}")
        assert matched, f"loss {loss}% round {round_idx + 1} failed (rc={rc}, code={code}, size={size})"
    qemu.run_cmd("setloss 0", until=r"set loss rate", timeout=5.0)


def run_small_loss_phase(
    qemu: QemuSession,
    base_url: str,
    loss: int,
    rounds: int,
    timeout: int,
) -> None:
    readme_size = README_PATH.stat().st_size
    qemu.run_cmd(f"setloss {loss}", until=r"set loss rate", timeout=5.0)
    print(f"  phase loss {loss}%: README ({readme_size} B) x{rounds}", flush=True)
    passed = 0
    for round_idx in range(rounds):
        code, size, elapsed, rc = curl_download(base_url + "README", dest_path=None, timeout=timeout)
        matched = rc == 0 and code == "200" and size == readme_size
        passed += int(matched)
        print(f"    round {round_idx + 1}: http={code} size={size} time={elapsed:.2f}s {'OK' if matched else 'FAIL'}")
    qemu.run_cmd("setloss 0", until=r"set loss rate", timeout=5.0)
    assert passed > 0, f"no request recovered at {loss}% loss"


def run_abort_phase(qemu: QemuSession, base_url: str, loss: int, rounds: int) -> None:
    qemu.run_cmd(f"setloss {loss}", until=r"set loss rate", timeout=5.0)
    print(f"  phase client abort (loss {loss}%): kill curl mid-stream x{rounds}", flush=True)
    for round_idx in range(rounds):
        proc = subprocess.Popen(
            ["curl", "-s", "--noproxy", "*", "-o", os.devnull, base_url + "largefile.bin"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        delay = 0.6 + 0.3 * round_idx
        time.sleep(delay)
        proc.kill()
        proc.wait()
        print(f"    round {round_idx + 1}: killed curl after {delay:.1f}s")
    qemu.run_cmd("setloss 0", until=r"set loss rate", timeout=5.0)


def run_concurrent_loss_phase(
    qemu: QemuSession,
    base_url: str,
    loss: int,
    conns: int,
    timeout: int,
) -> None:
    readme_size = README_PATH.stat().st_size
    qemu.run_cmd(f"setloss {loss}", until=r"set loss rate", timeout=5.0)
    print(f"  phase concurrent (loss {loss}%): {conns} parallel curl clients", flush=True)

    procs: list[tuple[subprocess.Popen[str], int]] = []
    started = time.monotonic()
    for idx in range(conns):
        path, expected_size = ("largefile.bin", LARGEFILE_SIZE) if idx % 2 == 0 else ("README", readme_size)
        proc = subprocess.Popen(
            [
                "curl", "-s", "--noproxy", "*",
                "-o", os.devnull, "-m", str(timeout),
                "-w", "%{http_code} %{size_download} %{time_total}",
                base_url + path,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        procs.append((proc, expected_size))

    passed = 0
    for proc, expected_size in procs:
        stdout, _ = proc.communicate()
        fields = (stdout or "").strip().split()
        if len(fields) >= 2 and fields[0] == "200" and fields[1] == str(expected_size):
            passed += 1
    elapsed = time.monotonic() - started
    qemu.run_cmd("setloss 0", until=r"set loss rate", timeout=5.0)
    print(f"    succeeded: {passed}/{conns} in {elapsed:.1f}s")
    assert passed == conns, f"concurrent loss {loss}% failed: {passed}/{conns}"


def main() -> int:
    parser = make_arg_parser("Severe packet-loss stress & zero memory leak audit")
    parser.add_argument("--rounds", type=int, default=2, help="Downloads per loss phase")
    parser.add_argument("--conns", type=int, default=8, help="Concurrent connections at 20%% loss")
    parser.add_argument("--quick", action="store_true", help="Run 1 round per phase")
    args = parser.parse_args()
    if args.quick:
        args.rounds = 1

    rst_port = get_rst_port(args)
    base_url = f"http://{args.host}:{args.port}/"
    expected_sha = sha256_file(LARGEFILE_PATH)

    with QemuSession(port=args.port, rst_port=rst_port, boot_cmd=None) as qemu:
        assert qemu.work_dir is not None
        audit_phase(qemu, "boot baseline", wait_sec=1)

        qemu.run_cmd("httpd &", until=r"httpd:\s+port", timeout=8.0, settle=0.2)

        run_large_loss_phase(qemu, base_url, 20, args.rounds, 120, expected_sha, qemu.work_dir)
        audit_phase(qemu, "after loss 20% (1MB)")

        run_large_loss_phase(qemu, base_url, 30, args.rounds, 180, expected_sha, qemu.work_dir)
        audit_phase(qemu, "after loss 30% (1MB)")

        run_small_loss_phase(qemu, base_url, 50, args.rounds, 90)
        audit_phase(qemu, "after loss 50% (README)")

        run_abort_phase(qemu, base_url, 30, max(3, args.rounds))
        audit_phase(qemu, "after client abort")

        run_concurrent_loss_phase(qemu, base_url, 20, args.conns, 240)
        audit_phase(qemu, "after concurrent 20%")

        # Post-stress health check at 0% loss
        verify_path = qemu.work_dir / "post_stress.bin"
        code, size, elapsed, rc = curl_download(base_url + "largefile.bin", dest_path=verify_path, timeout=30)
        assert rc == 0 and code == "200" and size == LARGEFILE_SIZE and sha256_file(verify_path) == expected_sha, (
            f"post-stress download failed: rc={rc}, code={code}, size={size}"
        )
        print(f"  post-stress sanity (loss 0%): 1 MB SHA-256 OK in {elapsed:.2f}s")

        audit_phase(qemu, "final flush (-f)", wait_sec=60, flush=True)
        kernel_out = qemu.run_cmd("memaudit -k", until=r"\[memaudit\] accounted", timeout=5.0)
        assert "leaked=0" in kernel_out, f"memaudit -k mismatch:\n{kernel_out}"
        qemu.assert_clean_console()

    print("PASS: telemetry/test_zero_leak_loss")
    return 0


if __name__ == "__main__":
    sys.exit(main())
