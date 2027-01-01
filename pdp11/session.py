# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
A PDP-11 with its terminals: the emulator as a separate process, without a window, and
the windows of the terminals at the other end of its serial lines.

The console is a VT100, a VT52 or a Tektronix 4010. A 4010 can also be on a second line,
beside a VT100 or VT52. Two emulators can run behind the windows: this one, and the Free
Pascal one in pascal/, which is much faster but has to be built first.

This belongs to the host's side, like main.py and gui.py (spec §19.6).
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pdp11 import tek4010_window, vt100_window
from pdp11.serial_line import Line, SecondLine

if TYPE_CHECKING:  # pragma: no cover -- typing only
    import tkinter as tk

WINDOWS = ("vt100", "vt52", "4010")            # the consoles that are windows
ENGINES = ("auto", "python", "pascal")
BAUD_RATES = (*tek4010_window.BAUD_RATES, 19200)
BREAK = b"\x05"                                 # Ctrl-E: see RAW_BREAK in terminal.py

PYTHON_ENGINE = [sys.executable, "-m", "pdp11.main"]
PASCAL_ENGINE = Path(__file__).resolve().parent.parent / "pascal" / "build" / "eleven13"

TerminalWindow = vt100_window.Window | tek4010_window.Window

POLL_MS = 200
GAP = 12                                        # between two windows


@dataclass
class Session:
    command: Sequence[str]                      # the emulator, without --console and --line2
    console: str = "vt100"
    second: bool = False                        # a 4010 on the second line
    baud: int | None = None                     # of the 4010, or else of the console
    machine: str = ""
    help: str = ""


def pascal_engine_does(second_line: bool = False) -> bool:
    """True when the Pascal emulator has been built, and is new enough for what is needed."""
    try:
        done = subprocess.run([PASCAL_ENGINE, "--help"], capture_output=True, timeout=10,
                              check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return b" raw " in done.stdout and (not second_line or b"--line2" in done.stdout)


def choose_engine(choice: str = "auto", second_line: bool = False) -> list[str]:
    if choice == "python":
        return PYTHON_ENGINE
    if pascal_engine_does(second_line):
        return [str(PASCAL_ENGINE)]
    if choice == "pascal":
        raise SystemExit(f"{PASCAL_ENGINE} does not run, or is too old for this. "
                         "Build it with: make -C pascal")
    return PYTHON_ENGINE


class Terminals:
    """The windows of one session. `ended` is called when it is over, with what went wrong,
    or with nothing."""

    def __init__(self, root: tk.Tk, session: Session, ended: Callable[[str], None]) -> None:

        self._root = root
        self._session = session
        self._ended = ended
        self._errors = tempfile.TemporaryFile()
        self._second = SecondLine() if session.second else None
        command = [*session.command, "--console", "raw"]
        if self._second is not None:
            command += ["--line2", self._second.device]
        self._line = Line(command, self._errors)
        self.exit_code: int | None = None

        self.windows: list[tk.Toplevel] = []
        widest = root.winfo_screenwidth() // 2 - GAP if session.second else None
        self.console = self._open(session.console, self._line, widest, 0)
        self.console.add_button("BREAK", lambda: self._line.send(BREAK))
        self.console.add_button("Power off", self.power_off)
        if session.help:
            self.console.add_button("Help", self._show_help)
        self.second_terminal: TerminalWindow | None = None
        if self._second is not None:
            self.second_terminal = self._open("4010", self._second, widest,
                                              root.winfo_screenwidth() // 2)
            self.windows[0].lift()
            self.windows[0].focus_force()
        root.after(POLL_MS, self._poll)

    def _open(self, kind: str, line: SecondLine, widest: int | None,
              left: int) -> TerminalWindow:
        import tkinter as tk

        top = tk.Toplevel(self._root)
        baud = self._session.baud
        window: TerminalWindow
        if kind == "4010":
            window = tek4010_window.Window(top, line, baud or tek4010_window.DEFAULT_BAUD,
                                           Path.cwd(), widest)
        else:
            if self._session.second or baud is None:
                baud = vt100_window.DEFAULT_BAUD
            window = vt100_window.Window(top, line, baud, kind == "vt52", widest)
        top.title(f"{top.title()} — PDP-{self._session.machine}")
        if self._session.second:
            top.geometry(f"+{left}+{GAP}")
        top.protocol("WM_DELETE_WINDOW", self.power_off)
        self.windows.append(top)
        return window

    def _show_help(self) -> None:
        import tkinter as tk

        top = tk.Toplevel(self.windows[0])
        top.title("Help")
        text = tk.Text(top, wrap=tk.WORD, width=76, height=32, padx=10, pady=10)
        text.insert(tk.END, self._session.help)
        text.configure(state=tk.DISABLED)
        text.pack(fill=tk.BOTH, expand=True)

    def power_off(self) -> None:
        from tkinter import messagebox

        if self._line.open and not messagebox.askokcancel(
                "Power off", f"Switch the PDP-{self._session.machine} off?\n\nWhat is on its disks "
                "stays there. What is only in its memory is lost.",
                parent=self.windows[0]):
            return
        self.end()

    def _poll(self) -> None:
        if self.exit_code is not None:
            return
        if self._line.open:
            self._root.after(POLL_MS, self._poll)
        else:                                   # it has ended by itself
            self.end()

    def end(self) -> None:
        if self.exit_code is not None:
            return
        for window in self.windows:
            window.destroy()
        self._root.update_idletasks()
        self._line.close()
        if self._second is not None:
            self._second.close()
        self.exit_code = self._line.wait(60.0)  # a snapshot takes a while
        self._errors.seek(0)
        message = self._errors.read().decode(errors="replace").strip()
        self._errors.close()
        if self.exit_code == 0:
            self._ended("")
        else:
            self._ended(message or f"The emulator ended with code {self.exit_code}.")


def open_root(purpose: str) -> tk.Tk:
    try:
        import tkinter as tk
    except ImportError as error:
        raise SystemExit(f"{purpose} needs tkinter. On Linux install the system's package for it, "
                         "such as python3-tk; on macOS and Windows it is part of Python. "
                         "For text in this window there is --console odt.") from error
    try:
        return tk.Tk()
    except tk.TclError as error:
        raise SystemExit(f"{purpose} needs a screen: {error}. For text in this window there is "
                         "--console odt.") from error


def run_session(session: Session) -> int:
    """Open the windows and wait until they are closed. Returns the emulator's exit code."""
    root = open_root("The terminal's window")
    root.withdraw()
    problems: list[str] = []

    def ended(message: str) -> None:
        problems.append(message)
        root.quit()

    try:
        terminals = Terminals(root, session, ended)
    except OSError as error:
        raise SystemExit(f"{session.command[0]} does not start: {error}") from error
    try:
        root.mainloop()
    except KeyboardInterrupt:
        terminals.end()
    if problems and problems[0]:
        print(problems[0], file=sys.stderr)
    return terminals.exit_code or 0
