# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""The emulator behind the terminals' windows (session.py, serial_line.py), and the second
serial line. Nothing here opens a window."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from pdp11 import session
from pdp11.control.front_panel import ODT
from pdp11.devices.dl11 import DL11, LINE2_BASE, LINE2_VECTOR
from pdp11.graphics.render_backend import DeviceBackend
from pdp11.graphics.terminal import RawTerminal, TerminalFrontend
from pdp11.main import (
    assemble,
    build_arg_parser,
    engine_arguments,
    main,
    session_from_arguments,
)
from pdp11.serial_line import Line, SecondLine
from pdp11.system_clock import SystemClock
from pdp11.tests.test_console import FakeBackend, make_board


class Busy(TerminalFrontend):
    """A terminal that can be too busy to take anything"""

    def __init__(self) -> None:
        self.busy = True
        self.typed: list[int] = []
        self.shown: list[int] = []

    def read(self) -> int | None:
        return self.typed.pop(0) if self.typed else None

    def write(self, byte: int) -> None:
        self.shown.append(byte)

    def ready(self) -> bool:
        return not self.busy


def run(clock: SystemClock, cycles: int) -> None:
    for _ in range(cycles // 0o100):
        for event in clock.advance(0o100):
            event()


def test_the_second_line_waits_for_its_terminal() -> None:
    clock, terminal = SystemClock(), Busy()
    line = DL11(clock, terminal, LINE2_BASE, LINE2_VECTOR)
    line.write_word(4, 0o100)
    line.write_word(6, ord("A"))
    run(clock, 0o100000)
    assert line.read_word(4) == 0o100 and terminal.shown == []       # still sending
    assert line.interrupt_pending() is None
    terminal.busy = False
    run(clock, 0o20000)
    assert terminal.shown == [ord("A")]
    assert line.interrupt_pending() == (0o304, 4)
    terminal.typed.append(ord("B"))
    line.write_word(4, 0)
    line.write_word(0, 0o100)
    run(clock, 0o20000)
    assert line.interrupt_pending() == (0o300, 4) and line.read_word(2) == ord("B")


def test_line2_is_at_176500_and_the_dz11_makes_room() -> None:
    line = SecondLine()
    try:
        def vectors(*options: str) -> dict[str, list[int]]:
            args = build_arg_parser().parse_args(["--machine", "11/03", *options])
            board = assemble(args, RawTerminal(FakeBackend()))
            found: dict[str, list[int]] = {}
            for device in board.devices:
                if device.name in ("DL11", "DZ11"):
                    found.setdefault(device.name, []).append(device._vector_rx)
            return found

        assert vectors() == {"DL11": [0o60], "DZ11": [0o300]}
        assert vectors("--line2", line.device) == {"DL11": [0o60, 0o300], "DZ11": [0o310]}
    finally:
        line.close()


def test_a_device_never_keeps_the_pdp11_waiting() -> None:
    line = SecondLine()
    device = DeviceBackend(line.device)
    assert device.getch() is None
    line.send(b"\177A")
    assert [device.getch(), device.getch(), device.getch()] == [0o177, 0o101, None]
    sent = 0
    while device.ready():                       # until nothing more fits in
        device.putch(sent % 128)
        sent += 1
        assert sent < 1_000_000
    received = bytearray()
    while len(received) < sent:
        received += line.receive(4096)
        device.flush()
    assert received == bytes(n % 128 for n in range(sent))
    assert device.ready()
    line.close()


def test_break_and_typing_ahead() -> None:
    terminal = RawTerminal(FakeBackend(b"AB\5C"))
    assert terminal.break_pending()
    assert terminal.read() == ord("C") and terminal.read() is None
    terminal = RawTerminal(FakeBackend(b"\3"))      # Ctrl-C is for the PDP-11
    assert not terminal.break_pending() and terminal.read() == 3


def test_odt_proceeds() -> None:
    board, _ = make_board()
    board.cpu.state.R[7] = 0o1234
    assert ODT(board, RawTerminal(FakeBackend(b"P\r"))).run() == "go"
    assert board.cpu.state.R[7] == 0o1234


# -- starting the emulator --------------------------------------------------------------

def test_the_engine_gets_no_options_for_windows() -> None:
    arguments = ["--machine", "11/03", "--console", "vt52", "--rk", "a b.img", "--line2=4010",
                 "--baud", "300", "--engine", "python", "--powerfail", "100", "--gui"]
    assert engine_arguments(arguments) == ["--machine", "11/03", "--rk", "a b.img",
                                           "--powerfail", "100"]
    assert engine_arguments(["--line2", "/dev/ttyS0"]) == ["--line2", "/dev/ttyS0"]


def test_what_the_windows_are_told() -> None:
    told = session_from_arguments(["--machine", "11/03", "--console", "vt52", "--line2", "4010",
                                   "--baud", "1200", "--engine", "python"])
    assert (told.console, told.second, told.baud, told.machine) == ("vt52", True, 1200, "11/03")
    assert told.command == [*session.PYTHON_ENGINE, "--machine", "11/03"]
    assert "Ctrl-E" in told.help


@pytest.mark.parametrize(("arguments", "complaint"), [
    ((), "--machine is required"),
    (("--machine", "11/03", "--memory", "9"), "invalid octal value: '9'"),
    (("--machine", "11/03", "--console", "4010", "--line2", "4010"), "second terminal"),
])
def test_wrong_options(arguments: tuple[str, ...], complaint: str) -> None:
    with pytest.raises(ValueError, match=complaint):
        session_from_arguments(["--boot", "rk", *arguments])


def fake_engine(path: Path, says: str) -> Path:
    path.write_text(f"#!/bin/sh\necho '{says}'\n", encoding="ascii")
    path.chmod(0o755)
    return path


def test_the_pascal_engine_is_used_if_it_is_new_enough(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def choose(second_line: bool) -> bool:
        return session.choose_engine("auto", second_line) != session.PYTHON_ENGINE

    monkeypatch.setattr(session, "PASCAL_ENGINE", tmp_path / "none")
    assert not choose(False)
    with pytest.raises(SystemExit, match="Build it"):
        session.choose_engine("pascal")
    monkeypatch.setattr(session, "PASCAL_ENGINE", fake_engine(tmp_path / "old", "odt"))
    assert not choose(False)
    monkeypatch.setattr(session, "PASCAL_ENGINE", fake_engine(tmp_path / "raw", "or raw (for"))
    assert choose(False) and not choose(True)
    monkeypatch.setattr(session, "PASCAL_ENGINE", fake_engine(tmp_path / "new", "a raw b --line2"))
    assert choose(True) and session.choose_engine("python") == session.PYTHON_ENGINE


def test_windows_need_a_screen(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("tkinter")
    if sys.platform == "darwin":
        pytest.skip("a Mac has always one")
    monkeypatch.delenv("DISPLAY", raising=False)
    with pytest.raises(SystemExit, match="--console odt"):
        main(["--machine", "11/03", "--engine", "python"])


def wait_for(condition: Callable[[], bool], seconds: float = 20) -> None:
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.005)


def test_a_program_that_does_not_start_says_why(tmp_path: Path) -> None:
    with (tmp_path / "errors").open("w+b") as errors:
        line = Line([*session.PYTHON_ENGINE, "--console", "raw", "--machine", "11/03",
                     "--rk", str(tmp_path / "no" / "disk")], errors)

        def ended() -> bool:
            line.receive(100)
            return not line.open

        wait_for(ended)
        line.close()
        assert line.wait() != 0
        errors.seek(0)
        assert b"disk" in errors.read()
