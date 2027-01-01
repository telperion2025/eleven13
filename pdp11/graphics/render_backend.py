# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
Render backends (spec §8): host-facing display/input. This module — and
main.py only — may touch host I/O and import time.* (§19.6); the
deterministic machine core never does (§5.6).

M2 implements StdioBackend, a non-blocking POSIX stdio backend (select +
os.read on fd 0), which is all the ODT shell and console DL11 need. The
curses text-grid backend (the §8 default for full-screen use) and the
optional pixel backend (pygame/tkinter, [pixel] extra) land in M7.

Character-encoding contract (§8): host keys are mapped to 7-bit ASCII by
truncation where a plausible match exists; keys with no 7-bit equivalent
(accented letters, emoji, …) are dropped with a DEBUG log note.
"""

from __future__ import annotations

import atexit
import logging
import os
import select
import sys
from abc import ABC, abstractmethod

_log = logging.getLogger(__name__)


class RenderBackend(ABC):
    """Host-facing I/O surface. getch() is NON-blocking (returns None when no
    key is pending) so the run loop can poll BREAK without stalling (§13)."""

    @abstractmethod
    def getch(self) -> int | None:
        """Next host key as a 7-bit ASCII byte, or None. Non-7-bit keys are
        dropped here with a debug-log note (§8)."""

    @abstractmethod
    def putch(self, byte: int) -> None:
        """Display one 7-bit byte from the guest."""

    @abstractmethod
    def flush(self) -> None:
        """Flush pending output to the host."""

    def ready(self) -> bool:
        """True when putch() can take a byte without waiting."""
        return True

    def at_eof(self) -> bool:
        """True when the host input stream is exhausted (e.g. piped stdin
        closed). Default: never EOF (interactive)."""
        return False

    def wait(self) -> bool:
        """Wait a moment for a key. False when keys do not come one by one."""
        return False

    def hung_up(self) -> bool:
        """True when this was a terminal and its window has been closed."""
        return False


class StdioBackend(RenderBackend):
    """M2 text backend: POSIX stdin/stdout via select (non-blocking getch)."""

    def __init__(self) -> None:
        self._buf: list[int] = []
        self._eof = False

    def at_eof(self) -> bool:
        return self._eof and not self._buf

    def getch(self) -> int | None:
        if self._buf:
            return self._buf.pop(0)
        if self._eof:
            return None
        ready, _, _ = select.select([sys.stdin], [], [], 0)   # non-blocking poll
        if not ready:
            return None
        try:
            data = os.read(0, 256)
        except OSError:                     # the terminal's window was closed
            data = b""
        if not data:
            self._eof = True                # host input stream exhausted
            return None
        for b in data:
            if b <= 0o177:
                self._buf.append(b)
            else:
                _log.debug("dropped non-7-bit host key 0x%02x (§8)", b)
        return self._buf.pop(0) if self._buf else None

    def wait(self) -> bool:
        select.select([sys.stdin], [], [], 0.1)
        return True

    def putch(self, byte: int) -> None:
        sys.stdout.write(chr(byte & 0o177))

    def flush(self) -> None:
        sys.stdout.flush()


class RawBackend(StdioBackend):
    """Standard input and output for --console raw: a terminal is put into raw mode, so
    that every key goes to the PDP-11 at once, and nothing is changed on the way."""

    def __init__(self) -> None:
        super().__init__()
        self._is_tty = os.isatty(0)
        if self._is_tty:
            import signal
            import termios
            import tty

            def note_hang_up(_signal: int, _frame: object) -> None:
                self._eof = True

            # macOS sends this when the terminal closes, Linux mostly lets reads end. Stop in
            # the normal way, so that the snapshot is written.
            signal.signal(signal.SIGHUP, note_hang_up)
            saved = termios.tcgetattr(0)

            def restore() -> None:
                if not self.hung_up():
                    termios.tcsetattr(0, termios.TCSANOW, saved)

            atexit.register(restore)
            tty.setraw(0, termios.TCSANOW)

    def hung_up(self) -> bool:
        return self._is_tty and self._eof

    def putch(self, byte: int) -> None:
        try:
            os.write(1, bytes([byte & 0o177]))
        except OSError:
            pass                            # nobody is reading any more


class DeviceBackend(RenderBackend):
    """--line2: a terminal device other than standard input and output. It never keeps
    the PDP-11 waiting. When the device can take no more, ready() is false, and the
    serial interface stays busy."""

    def __init__(self, path: str) -> None:
        self._fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        self._received = bytearray()
        self._unsent = b""

    def getch(self) -> int | None:
        if not self._received:
            try:
                self._received += os.read(self._fd, 256)
            except OSError:                 # nothing there, or the terminal has gone
                return None
        return self._received.pop(0) & 0o177 if self._received else None

    def ready(self) -> bool:
        self.flush()
        return not self._unsent

    def putch(self, byte: int) -> None:
        self._unsent += bytes([byte & 0o177])

    def flush(self) -> None:
        if self._unsent:
            try:
                self._unsent = self._unsent[os.write(self._fd, self._unsent):]
            except BlockingIOError:
                pass
            except OSError:                 # nobody is reading any more
                self._unsent = b""
