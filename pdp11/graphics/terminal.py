# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
Abstract terminal frontend interface (spec §8, §3 layout).

The DL11 console connects to a virtual terminal through this interface;
host keyboard input maps to the terminal's input queue and terminal output
flows back out. No module outside graphics/ touches host I/O (§8) — the
only host-I/O implementations live in render_backend.py.

Character-encoding contract (§8): the virtual terminals are strictly 7-bit
ASCII devices, as the real ones were. Host Unicode keys map to 7-bit ASCII
by truncation/modulo where a plausible match exists; keys with no 7-bit
equivalent are dropped with a debug-log note, never passed through as
multi-byte garbage.

M2 implements ConsoleTerminal (a plain text terminal over a RenderBackend);
M7 implements the LA36 hardcopy terminal (la36.py). The terminals with a screen
(vt100.py, tek4010.py) are at the other end of a serial line, in a window of their
own; here that line is a RawTerminal.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections import deque

_log = logging.getLogger(__name__)

BREAK_BYTE = 0o003  # host Ctrl-C is the BREAK key (§13)
RAW_BREAK = 0o005   # but Ctrl-E from a terminal's window: Ctrl-C is for the PDP-11


class TerminalFrontend(ABC):
    """The guest-facing side of a virtual terminal: the DL11 reads input
    bytes from it and writes output bytes to it."""

    name: str = "terminal"
    echoes = True          # the host shows what is typed at the ODT prompt

    @abstractmethod
    def read(self) -> int | None:
        """Next input byte (7-bit ASCII) from the host, or None if none pending."""

    @abstractmethod
    def write(self, byte: int) -> None:
        """Send one guest output byte (7-bit) to the host display."""

    def ready(self) -> bool:
        """True when write() can take a byte without waiting."""
        return True

    def break_pending(self) -> bool:
        """True if the BREAK key (§13) is pending in the input queue.
        Default: no BREAK source."""
        return False

    def at_eof(self) -> bool:
        """True when host input is exhausted (non-interactive stdin)."""
        return False

    def wait(self) -> bool:
        """Wait a moment for host input. False when there is nothing to wait for,
        because all input is there from the start."""
        return False


class BackendTerminal(TerminalFrontend):
    """Shared host-input queue over a RenderBackend (M2; the M7 escape-sequence
    terminals vt100.py/la36.py subclass it). read() is non-blocking, returns
    7-bit bytes only — host keys with no 7-bit equivalent are dropped here
    with a debug-log note (§8) — and never the BREAK byte, which break_pending()
    reports. Subclasses implement write() (plain console, raw, LA36)."""

    break_byte = BREAK_BYTE

    def __init__(self, backend: RenderBackend) -> None:  # noqa: F821 — typing only
        from pdp11.graphics.render_backend import RenderBackend  # local: avoid cycle
        self._backend: RenderBackend = backend
        self._queue: deque[int] = deque()    # popleft() is O(1), unlike list.pop(0)
        self._break = False

    def _fill(self) -> None:
        while True:
            b = self._backend.getch()
            if b is None:
                return
            if b == self.break_byte:
                self._break = True
                if not self.echoes:          # a person typed what is still unread, and not
                    self._queue.clear()      # for the ODT prompt
            elif b <= 0o177:
                self._queue.append(b)
            else:
                _log.debug("dropped non-7-bit host key 0x%02x (§8)", b)

    def read(self) -> int | None:
        if not self._queue:
            self._fill()
        return self._queue.popleft() if self._queue else None

    def break_pending(self) -> bool:
        if not self._queue:
            self._fill()
        pressed, self._break = self._break, False
        return pressed

    def at_eof(self) -> bool:
        return not self._queue and self._backend.at_eof()

    def wait(self) -> bool:
        self._break = False                  # the PDP-11 has stopped already
        return self._backend.wait()


class ConsoleTerminal(BackendTerminal):
    """A plain text terminal over a RenderBackend (M2): output passes through
    with a hard 7-bit mask (§8)."""

    name = "console"

    def write(self, byte: int) -> None:
        self._backend.putch(byte & 0o177)     # hard 7-bit mask (§8)
        self._backend.flush()


class RawTerminal(BackendTerminal):
    """--console raw and --line2: a terminal that does all of its own work, such as a
    Tektronix 4010. Every character goes through, also NUL and DEL, which are coordinates to a
    4010. The host does not echo what is typed, so the ODT shell has to."""

    name = "raw"
    echoes = False
    break_byte = RAW_BREAK

    BREAK_POLL = 100       # instructions between two looks at the host's input

    def __init__(self, backend: RenderBackend) -> None:  # noqa: F821
        super().__init__(backend)
        self._countdown = 0

    def ready(self) -> bool:
        return self._backend.ready()

    def write(self, byte: int) -> None:
        self._backend.putch(byte & 0o177)
        self._backend.flush()

    def break_pending(self) -> bool:
        if self._countdown:
            self._countdown -= 1
            return False
        self._countdown = self.BREAK_POLL
        self._fill()                                # BREAK overtakes what is still unread
        # When the terminal has gone, stop too: ODT then finds no input and quits.
        return super().break_pending() or self._backend.hung_up()
