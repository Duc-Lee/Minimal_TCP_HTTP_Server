#!/usr/bin/env python3
"""Test runner for xv6-riscv TCP/IP, HTTP/1.1, and telemetry suites."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class TestSuite:
    module: str
    category: str
    description: str
    slow: bool = False


SUITES: tuple[TestSuite, ...] = (
    # TCP protocol & congestion control
    TestSuite("tests.tcp.test_fsm_and_rst", "tcp", "3-way handshake, RST, half-close, fragmentation & abort"),
    TestSuite("tests.tcp.test_edge_and_2msl", "tcp", "Kernel edge selftest, garbage/RST, abort & 2MSL TIME_WAIT"),
    TestSuite("tests.tcp.test_bbr_vs_reno", "tcp", "Reno vs Google BBR throughput at 10% packet loss"),
    TestSuite("tests.tcp.test_hwclock_rate", "tcp", "RISC-V hwclock calibration, monotonicity, RTT & delivery_rate"),
    TestSuite("tests.tcp.test_concurrency", "tcp", "Multi-round concurrent TCP transfers & zero-leak check"),
    # HTTP/1.1 & zero-copy sendfile
    TestSuite("tests.http.test_http11_keepalive", "http", "HTTP/1.1 Keep-Alive, MIME, long headers & 8-worker pool"),
    TestSuite("tests.http.test_sendfile_zerocopy", "http", "sys_sendfile() correctness & 1 MB SHA-256 integrity"),
    TestSuite("tests.http.test_load_stress", "http", "200 reqs @ 50 concurrency, memaudit & rdcycle CPU savings"),
    # Kernel telemetry, audit & heavy loss stress
    TestSuite("tests.telemetry.test_event_ring", "telemetry", "SYS_tcpevents ring buffer, 11-state FSM & plot smoke"),
    TestSuite("tests.telemetry.test_mbuf_audit", "telemetry", "L2/L3 mbuf JSON telemetry, 300ms overhead & ANSI watchdog"),
    TestSuite("tests.telemetry.test_zero_leak_loss", "telemetry", "Severe 20/30/50% loss stress & zero-leak audit", slow=True),
    TestSuite("tests.telemetry.test_cc_loss_matrix", "telemetry", "Basic/Reno/BBR benchmark matrix across 0/5/10/20% loss", slow=True),
)


def select_suites(filters: list[str], include_all: bool) -> list[TestSuite]:
    if filters:
        keywords = [item.lower() for item in filters]
        return [
            suite for suite in SUITES
            if any(kw in suite.module.lower() or kw == suite.category for kw in keywords)
        ]
    if include_all:
        return list(SUITES)
    return [suite for suite in SUITES if not suite.slow]


def main() -> int:
    parser = argparse.ArgumentParser(description="Run xv6-riscv automated test suites")
    parser.add_argument("filters", nargs="*", help="Optional suite/category keywords (e.g. tcp, http, bbr, sendfile)")
    parser.add_argument("--all", action="store_true", help="Include long-running stress & matrix suites")
    parser.add_argument("--list", action="store_true", help="List available test suites and exit")
    parser.add_argument("--keep-going", action="store_true", help="Continue running remaining suites after a failure")
    parser.add_argument("--host", default="127.0.0.1", help="Target host IP")
    parser.add_argument(
        "--base-port",
        type=int,
        default=int(os.environ.get("XV6_BASE_PORT", 20080)),
        help="Starting forwarded host port",
    )
    args = parser.parse_args()

    if args.list:
        print("Available test suites:")
        for suite in SUITES:
            tag = "[slow]" if suite.slow else "[std] "
            print(f"  {tag} {suite.module:<38s} - {suite.description}")
        return 0

    selected = select_suites(args.filters, include_all=args.all)
    if not selected:
        print(f"No matching test suites for: {' '.join(args.filters)}", file=sys.stderr)
        print("Use --list to inspect available suites.", file=sys.stderr)
        return 1

    if not (PROJECT_ROOT / "kernel" / "kernel").exists() or not (PROJECT_ROOT / "fs.img").exists():
        print("Missing build artifacts (kernel/kernel or fs.img). Run: make kernel/kernel fs.img", file=sys.stderr)
        return 2

    env = os.environ.copy()
    prev_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{PROJECT_ROOT}:{prev_pythonpath}" if prev_pythonpath else str(PROJECT_ROOT)

    results: list[tuple[str, bool, float]] = []
    for idx, suite in enumerate(selected):
        port = args.base_port + idx * 4
        rst_port = port + 1
        cmd = [
            sys.executable, "-m", suite.module,
            "--host", args.host,
            "--port", str(port),
            "--rst-port", str(rst_port),
        ]
        suite_env = env.copy()
        suite_env["XV6_PORT"] = str(port)
        suite_env["XV6_RST_PORT"] = str(rst_port)

        print(f"\n=== [{idx + 1}/{len(selected)}] {suite.module} (port={port}) ===", flush=True)
        started = time.monotonic()
        exit_code = subprocess.run(cmd, env=suite_env, cwd=str(PROJECT_ROOT)).returncode
        elapsed = time.monotonic() - started
        passed = exit_code == 0
        results.append((suite.module, passed, elapsed))

        if not passed and not args.keep_going:
            break

    print("\n=== TEST SUMMARY ===")
    total_time = sum(elapsed for _, _, elapsed in results)
    failed = 0
    for module, passed, elapsed in results:
        status = "PASS" if passed else "FAIL"
        if not passed:
            failed += 1
        print(f"  [{status}] {module:<38s} ({elapsed:5.2f}s)")
    print(f"Total: {len(results) - failed}/{len(results)} passed in {total_time:.2f}s")

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
