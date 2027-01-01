# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
The serial lines between a terminal's window and the emulator, which is a separate
process: pseudo-terminals. The window has one end, and the emulator has the other.

The windows read a line at a real line's speed. When a terminal falls behind, or is
busy, it stops reading, and the emulator waits.
"""

from __future__ import annotations

import os
import signal
import subprocess
from collections.abc import Sequence
from typing import IO


class SecondLine:
    """A line that a program can open as a terminal device, for --line2."""

    def __init__(self) -> None:
        import tty  # here, because Windows has neither this nor pseudo-terminals

        self._fd, self._far_end = os.openpty()
        tty.setraw(self._far_end)               # nothing may change what goes through
        os.set_blocking(self._fd, False)
        self._unsent = b""
        self.open = True
        self.device = os.ttyname(self._far_end)

    def send(self, data: bytes) -> None:
        self._unsent += data
        self.flush()

    def flush(self) -> None:
        """Pass on what the program had no room for."""
        if self._unsent and self.open:
            try:
                self._unsent = self._unsent[os.write(self._fd, self._unsent):]
            except BlockingIOError:
                pass
            except OSError:
                self._unsent = b""

    def receive(self, count: int) -> bytes:
        """At most `count` bytes, without waiting. `open` turns false when the program has
        gone and all it wrote has been read."""
        if not self.open:
            return b""
        try:
            data = os.read(self._fd, count)
        except BlockingIOError:
            return b""
        except OSError:                         # Linux says so when the other end is closed
            data = b""
        if not data:
            self.open = False
        return data

    def close(self) -> None:
        self.open = False
        os.close(self._fd)
        os.close(self._far_end)


class Line(SecondLine):
    """The line to a program that runs on it, as its standard input and output."""

    def __init__(self, command: Sequence[str], errors: IO[bytes] | None = None) -> None:
        super().__init__()
        try:
            self.process = subprocess.Popen(command, stdin=self._far_end, stdout=self._far_end,
                                            stderr=errors, start_new_session=True)
        except OSError:
            super().close()
            raise
        os.close(self._far_end)                 # so that the line dies with the program

    def close(self) -> None:
        """Hang up. The emulator then stops, and writes its snapshot if there is one to be
        written."""
        self.open = False
        os.close(self._fd)

    def wait(self, patience: float = 5.0) -> int:
        """Wait until the program has ended, after close(). Returns its exit code."""
        try:
            return self.process.wait(patience)
        except subprocess.TimeoutExpired:
            self.process.send_signal(signal.SIGTERM)
        try:
            return self.process.wait(1.0)
        except subprocess.TimeoutExpired:
            self.process.kill()
            return self.process.wait()
