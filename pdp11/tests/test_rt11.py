# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
Boots real RT-11 disks from images/ and types commands at the monitor prompt.

These are whole-machine tests: they fail if the CPU, the interrupt system, the
console, the clock or a disk controller misbehaves enough to upset an operating
system. The images are copied first because RT-11 writes to its system disk.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from pdp11.main import assemble, build_arg_parser
from pdp11.tests.test_console import ConsoleTerminal, FakeBackend

pytestmark = pytest.mark.slow

IMAGES = Path(__file__).parents[2] / "images"
RX01_V4 = "RT-11_v4.0_ORIGINAL_DISKS/{0}/{0}.img".format("RT-11 v4.0 BIN RX01 1-7 (ORIGINAL DISK)")
RK05_V4 = "RTV4RK.00"
RL02_V5 = "RTV5RL.03"


class Machine:
    """A booted machine with a scripted console. It has 128K words of memory at
    most: with the 11/70's full 4 MB, V5.3 spends 13 million instructions finding
    out how much there is."""

    def __init__(self, image: str, tmp_path: Path, machine: str, device: str) -> None:
        self.disk = tmp_path / "system.dsk"
        shutil.copyfile(IMAGES / image, self.disk)
        self.backend = FakeBackend()
        args = build_arg_parser().parse_args(
            ["--machine", machine, "--boot", device,
             *(["--memory", "400000"] if machine in ("11/70", "11/94") else []),
             "--rl" if device == "rl" else "--rk" if device == "rk" else "--disk", str(self.disk)])
        self.board = assemble(args, ConsoleTerminal(self.backend))

    def run_until(self, text: str, max_instructions: int = 5_000_000) -> str:
        """Run until `text` appears in new console output; return that output."""
        start = len(self.backend.output)
        step = self.board.cpu.step
        for _ in range(max_instructions // 2000):
            for _ in range(2000):
                step()
            out = "".join(chr(b & 0o177) for b in self.backend.output[start:]).replace("\r", "")
            assert not self.board.cpu.state.halted, f"CPU halted; console: {out!r}"
            if text in out:
                return out
        pytest.fail(f"{text!r} never appeared; console: {out!r}")

    def command(self, line: str) -> str:
        """Type a command at the `.` prompt and return everything it printed."""
        self.backend.input.extend(line.encode() + b"\r")
        return self.run_until("\n.")


@pytest.mark.parametrize(("machine", "processor"), [
    ("11/03", "LSI-11 Processor"),
    ("11/20", "PDP 11/15,20 Processor"),
    ("11/70", "PDP 11/70 Processor\nFP11 Hardware Floating Point Unit"),
])
def test_rt11_v4_from_rk05(tmp_path: Path, machine: str, processor: str) -> None:
    rt11 = Machine(RK05_V4, tmp_path, machine, "rk")
    assert "RT-11SJ  V04.00" in rt11.run_until("D 56=0\n\n.")
    assert processor in rt11.command("SHOW CONFIG")


def test_rt11_v4_from_rx01_writes_files(tmp_path: Path) -> None:
    rt11 = Machine(RX01_V4, tmp_path, "11/03", "rx")
    rt11.run_until("D 56=0\n\n.")
    listing = rt11.command("DIR *.TXT")
    assert "V4USER.TXT" in listing
    rt11.command("COPY V4USER.TXT COPY.TXT")
    assert "COPY  .TXT" in rt11.command("DIR *.TXT")
    assert "Welcome to RT-11 Version 4" in rt11.command("TYPE COPY.TXT")


@pytest.mark.parametrize("machine", ["11/03", "11/70", "11/94"])
def test_rt11_v5_from_rl02(tmp_path: Path, machine: str) -> None:
    rt11 = Machine(RL02_V5, tmp_path, machine, "rl")
    rt11.run_until("Welcome to RT-11 V5.3")
