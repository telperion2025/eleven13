# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""The real windows: a ready-made system from the start window, RT-11 on the VT52, and the
demonstration on the 4010 beside it. Needs a screen, and is skipped without one."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pdp11 import gui
from pdp11.graphics.tek4010 import Vector
from pdp11.tek4010_window import Window as Tek4010Window
from pdp11.vt100_window import Window as VT100Window

if TYPE_CHECKING:
    import tkinter as tk

pytestmark = pytest.mark.slow


@pytest.fixture
def root() -> Iterator[tk.Tk]:
    tkinter = pytest.importorskip("tkinter")
    try:
        root = tkinter.Tk()
    except tkinter.TclError as error:
        pytest.skip(f"no screen: {error}")
    yield root
    root.destroy()


def test_a_ready_made_system_with_two_terminals(
        root: tk.Tk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gui, "save_setup", lambda _setup: None)
    monkeypatch.setattr(gui, "load_recent", lambda: [])
    monkeypatch.setattr(gui, "add_recent", lambda _path: [])

    def wait_for(condition: Callable[[], bool]) -> None:
        end = time.monotonic() + 60
        while not condition():
            assert time.monotonic() < end, "timed out"
            root.update()
            time.sleep(0.003)

    window = gui.StartWindow(root, gui.Setup())
    window.start(gui.prepare(gui.READY_MADE[0], tmp_path))
    session = window.terminals
    assert session is not None and root.state() == "withdrawn"
    vt52, tek4010 = session.console, session.second_terminal
    assert isinstance(vt52, VT100Window) and isinstance(tek4010, Tek4010Window)

    def last_line() -> str:
        return vt52.terminal.text()[vt52.terminal.cursor.row]

    wait_for(lambda: ".D 56=0" in vt52.terminal.text() and last_line() == ".")
    for character in "RUN DX0:TEKDEM\r":
        vt52.terminal.key(ord(character))
    wait_for(lambda: tek4010.terminal.mode == "alpha" and len(tek4010.terminal.stored) > 100)
    vt52.terminal.keypad("1")
    wait_for(lambda: tek4010.terminal.bells == 1)
    vectors = [mark for mark in tek4010.terminal.stored if isinstance(mark, Vector)]
    assert vectors[0] == Vector(100, 700, 100, 80) and len(vectors) > 300

    session.end()
    assert session.exit_code == 0 and window.terminals is None
    root.update()
    assert root.state() == "normal"             # the start window is back
