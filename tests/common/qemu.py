"""QEMU process lifecycle and UART console helpers for xv6-riscv tests."""

from __future__ import annotations

import argparse
import os
import re
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, BinaryIO, Optional, Pattern, Union

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS_DIR = PROJECT_ROOT / "artifacts"
KERNEL_PATH = PROJECT_ROOT / "kernel" / "kernel"
FS_IMG_PATH = PROJECT_ROOT / "fs.img"
README_PATH = PROJECT_ROOT / "README"
LARGEFILE_PATH = PROJECT_ROOT / "user" / "largefile.bin"
LARGEFILE_SIZE = 1048576


def make_arg_parser(description: str = "") -> argparse.ArgumentParser:
    """Create the shared CLI argument parser for test suites."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--host", default="127.0.0.1", help="Target host IP")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("XV6_PORT", 20080)),
        help="Forwarded host port mapped to xv6 guest port 80",
    )
    parser.add_argument(
        "--rst-port",
        type=int,
        default=None,
        help="Forwarded host port mapped to closed xv6 guest port 81 (default: port + 1)",
    )
    return parser


def get_rst_port(args: argparse.Namespace) -> int:
    if getattr(args, "rst_port", None) is not None:
        return int(args.rst_port)
    return int(os.environ.get("XV6_RST_PORT", args.port + 1))


def qemu_command(
    port: int = 20080,
    rst_port: int = 20081,
    pcap_file: Optional[str] = None,
    smp: int = 3,
    memory: str = "128M",
) -> list[str]:
    """Return the QEMU RISC-V command line with e1000 user networking."""
    if pcap_file is None:
        pcap_file = os.environ.get("XV6_PCAP")

    cmd = [
        "qemu-system-riscv64",
        "-machine", "virt",
        "-bios", "none",
        "-kernel", str(KERNEL_PATH),
        "-m", memory,
        "-smp", str(smp),
        "-nographic",
        "-global", "virtio-mmio.force-legacy=false",
        "-drive", f"file={FS_IMG_PATH},if=none,format=raw,id=x0",
        "-device", "virtio-blk-device,drive=x0,bus=virtio-mmio-bus.0",
        "-netdev", f"user,id=net0,hostfwd=tcp::{port}-:80,hostfwd=tcp::{rst_port}-:81",
        "-device", "e1000,netdev=net0,bus=pcie.0",
    ]
    if pcap_file:
        cmd += ["-object", f"filter-dump,id=f1,netdev=net0,file={pcap_file}"]
    return cmd


def is_port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.25) -> bool:
    """Return True if a TCP listener accepts connections on host:port."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for_port(port: int, host: str = "127.0.0.1", timeout: float = 6.0) -> bool:
    """Poll until a TCP port accepts connections or timeout expires."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if is_port_open(port, host=host, timeout=0.2):
            return True
        time.sleep(0.1)
    return False


class QemuSession:
    """Context manager wrapping an isolated xv6-riscv QEMU instance and its UART log."""

    def __init__(
        self,
        port: int = 20080,
        rst_port: Optional[int] = None,
        boot_cmd: Optional[str] = "httpd &\n",
        pcap_file: Optional[str] = None,
        log_path: Optional[Union[str, Path]] = None,
        wait_prompt: bool = True,
        boot_timeout: float = 12.0,
    ) -> None:
        self.port = port
        self.rst_port = rst_port if rst_port is not None else port + 1
        self.boot_cmd = boot_cmd
        self.pcap_file = pcap_file
        self.wait_prompt = wait_prompt
        self.boot_timeout = boot_timeout

        self._temp_dir: Optional[tempfile.TemporaryDirectory[str]] = None
        self._explicit_log = Path(log_path) if log_path is not None else None
        self.log_path: Optional[Path] = self._explicit_log
        self.work_dir: Optional[Path] = None
        self._log_file: Optional[BinaryIO] = None
        self.proc: Optional[subprocess.Popen[bytes]] = None

    def __enter__(self) -> "QemuSession":
        if not KERNEL_PATH.exists() or not FS_IMG_PATH.exists():
            raise FileNotFoundError(
                "Missing build artifacts (kernel/kernel or fs.img). "
                "Run: make kernel/kernel fs.img"
            )
        if is_port_open(self.port):
            raise RuntimeError(f"Port {self.port} is already in use")

        self._temp_dir = tempfile.TemporaryDirectory(prefix="xv6_test_")
        self.work_dir = Path(self._temp_dir.name)
        if self._explicit_log is None:
            self.log_path = self.work_dir / "console.log"
        else:
            self._explicit_log.parent.mkdir(parents=True, exist_ok=True)
            self.log_path = self._explicit_log

        self._log_file = open(self.log_path, "wb")
        cmd = qemu_command(self.port, self.rst_port, pcap_file=self.pcap_file)
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=self._log_file,
            stderr=subprocess.STDOUT,
            cwd=str(PROJECT_ROOT),
        )
        self.proc = proc

        try:
            if self.wait_prompt:
                match, _ = self.wait_log(r"\$\s*", start_pos=0, timeout=self.boot_timeout)
                if match is None:
                    raise RuntimeError(
                        f"Timed out waiting for xv6 shell prompt on port {self.port}.\n"
                        f"Console tail:\n{self.read_log()[-800:]}"
                    )
            else:
                time.sleep(2.0)

            if not self.is_alive():
                raise RuntimeError(
                    f"QEMU exited early with code {proc.returncode} (port {self.port}).\n"
                    f"Console:\n{self.read_log()[-800:]}"
                )

            if self.boot_cmd:
                pos = self.log_pos()
                self.send_raw(self.boot_cmd)
                if "httpd" in self.boot_cmd:
                    match, chunk = self.wait_log(r"httpd:\s+port", start_pos=pos, timeout=8.0)
                    if match is None and not wait_for_port(self.port, timeout=4.0):
                        raise RuntimeError(f"httpd did not become ready:\n{chunk[-500:]}")
                    time.sleep(0.2)
                else:
                    time.sleep(0.5)
        except Exception:
            self.close()
            raise

        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def is_alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def read_log(self) -> str:
        if self._log_file is not None:
            self._log_file.flush()
        if self.log_path is None or not self.log_path.exists():
            return ""
        return self.log_path.read_text(encoding="utf-8", errors="replace")

    def log_pos(self) -> int:
        return len(self.read_log())

    def send_raw(self, text: Union[str, bytes]) -> None:
        if self.proc is None or self.proc.stdin is None:
            raise RuntimeError("QEMU stdin is not available")
        payload = text.encode("utf-8") if isinstance(text, str) else text
        self.proc.stdin.write(payload)
        self.proc.stdin.flush()

    def send_cmd(self, cmd: str) -> None:
        self.send_raw(cmd.rstrip("\n") + "\n")

    def wait_log(
        self,
        pattern: Union[str, Pattern[str]],
        start_pos: int = 0,
        timeout: float = 15.0,
        poll_interval: float = 0.1,
        settle: float = 0.0,
    ) -> tuple[Optional[re.Match[str]], str]:
        regex = re.compile(pattern) if isinstance(pattern, str) else pattern
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            chunk = self.read_log()[start_pos:]
            match = regex.search(chunk)
            if match:
                if settle > 0:
                    time.sleep(settle)
                    chunk = self.read_log()[start_pos:]
                return match, chunk
            if not self.is_alive():
                break
            time.sleep(poll_interval)
        return None, self.read_log()[start_pos:]

    def run_cmd(
        self,
        cmd: str,
        until: Optional[Union[str, Pattern[str]]] = None,
        timeout: float = 10.0,
        settle: float = 0.1,
    ) -> str:
        """Send a shell command and optionally wait until a regex matches its output."""
        pos = self.log_pos()
        self.send_cmd(cmd)
        if until is None:
            time.sleep(settle if settle > 0 else 0.25)
            return self.read_log()[pos:]
        _, chunk = self.wait_log(until, start_pos=pos, timeout=timeout, settle=settle)
        return chunk

    def assert_clean_console(self) -> None:
        """Verify no kernel panic or mbuf double-free occurred during the session."""
        log = self.read_log()
        if re.search(r"\bpanic\b", log):
            raise AssertionError(f"Kernel panic detected in console log:\n{log[-1200:]}")
        if "[mbuf] BUG" in log:
            raise AssertionError(f"mbuf BUG detected in console log:\n{log[-1200:]}")

    def close(self) -> None:
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=2.5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=2.5)
            self.proc = None

        if self._log_file is not None:
            try:
                self._log_file.close()
            finally:
                self._log_file = None

        if self._temp_dir is not None:
            self._temp_dir.cleanup()
            self._temp_dir = None
