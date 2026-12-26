"""
A window that is a Tektronix 4010, with a program at the other end of its line.

    tek4010 [--baud N] COMMAND...

runs COMMAND, normally an emulator with `--console raw`, on a pseudo-terminal and
shows what it writes. `eleven13 --console 4010` does this with eleven13 itself. The
emulator is a separate process, so that drawing does not slow the PDP-11 down, and
so that the Free Pascal version, which has no window of its own, can use it too.

The line has a real line's speed. When the terminal falls behind, or is busy because
the page is full, it stops reading, and the emulator waits.

The terminal itself is pdp11/graphics/tek4010.py. Only this module knows tkinter,
and it imports it late, so that the tests can import the module without it.
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from pdp11.graphics.tek4010 import (
    ALPHA,
    DOT_X,
    DOT_Y,
    ERASE_TIME,
    GIN,
    HEIGHT,
    WIDTH,
    Character,
    Mark,
    Tek4010,
    Vector,
    glyph_runs,
    hard_copy,
)

if TYPE_CHECKING:  # pragma: no cover -- typing only
    import tkinter as tk

BAUD_RATES = (150, 300, 600, 1200, 2400, 4800, 9600)      # those of the 4010
DEFAULT_BAUD = 9600

TICK_MS = 15
BORDER = 24                    # around the picture, in points
GLASS = "#0c1c13"              # the tube, and what is stored on it
STORED = "#4fe88a"
WRITING = "#e4ffec"            # where the beam has just been
CURSOR = "#2f9f5c"             # drawn, but too faint to be stored
HELD = "#1f5c38"
FLOODED = "#8dffb8"            # the whole screen, when it is erased
GLOW_TIME = 0.08
HOLD_TIME = 90.0
CURSOR_PERIOD = 0.5


class Line:
    """The serial line to a program that runs on a pseudo-terminal."""

    def __init__(self, command: Sequence[str]) -> None:
        import tty  # here, because Windows has neither this nor pseudo-terminals

        self._fd, slave = os.openpty()
        tty.setraw(slave)                       # nothing may change what goes through
        try:
            self.process = subprocess.Popen(command, stdin=slave, stdout=slave,
                                            start_new_session=True)
        except OSError:
            os.close(self._fd)
            raise
        finally:
            os.close(slave)
        os.set_blocking(self._fd, False)
        self._unsent = b""
        self.open = True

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

    def close(self, patience: float = 5.0) -> int:
        """Hang up. The emulator then stops, and writes its snapshot if there is one to be
        written. Returns its exit code."""
        self.open = False
        os.close(self._fd)
        try:
            code = self.process.wait(patience)
        except subprocess.TimeoutExpired:
            self.process.send_signal(signal.SIGTERM)
            try:
                code = self.process.wait(1.0)
            except subprocess.TimeoutExpired:
                self.process.kill()
                code = self.process.wait()
        return code


class Window:
    """The screen, the keys and the clock"""

    def __init__(self, root: tk.Tk, line: Line, baud: int, directory: Path) -> None:
        import tkinter as tk

        self._root = root
        self._line = line
        self._byte_time = 10 / baud             # a start bit, eight bits, a stop bit
        self._directory = directory             # for hard copies
        self.terminal = Tek4010(line.send)
        self._scale = 1.0
        self._shown = 0                         # how many of the stored marks are on the canvas
        self._erasures = self._bells = self._copies = 0
        self._redraw = False
        self._glowing: list[tuple[float, int]] = []
        self._free_at = time.monotonic()        # when the terminal can take the next byte
        self._last_data = self._free_at
        self._erased_at = float("-inf")
        self._held = False
        self._notice = ""

        root.title("Tektronix 4010")
        root.configure(bg="#c9c4b4")
        bar = tk.Frame(root, bg="#c9c4b4")
        bar.pack(side=tk.BOTTOM, fill=tk.X)
        for text, command in (("PAGE", self.page), ("RESET", self.reset),
                              ("MAKE COPY", self.copy)):
            tk.Button(bar, text=text, command=command, takefocus=0,
                      highlightbackground="#c9c4b4").pack(side=tk.LEFT, padx=4, pady=4)
        self._status = tk.Label(bar, bg="#c9c4b4", fg="#222222", anchor=tk.W)
        self._status.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=8)
        shape = (WIDTH + 2 * BORDER, HEIGHT + 2 * BORDER)
        room = min((root.winfo_screenwidth() - 40) / shape[0],
                   (root.winfo_screenheight() - 160) / shape[1], 1.0)
        self._canvas = tk.Canvas(root, width=int(shape[0] * room), height=int(shape[1] * room),
                                 bg=GLASS, highlightthickness=0)
        self._canvas.pack(fill=tk.BOTH, expand=True)
        self._canvas.bind("<Configure>", self._resized)
        self._canvas.bind("<Motion>", self._pointed)
        self._canvas.bind("<Button-1>", self._clicked)
        root.bind("<Key>", self._key)
        root.bind("<<Paste>>", self._paste)
        root.focus_force()
        root.after(TICK_MS, self._tick)

    # -- keys and mouse ----------------------------------------------------------------
    def _key(self, event: tk.Event[tk.Misc]) -> None:
        self._wake()
        if event.keysym in ("Left", "Right", "Up", "Down"):
            if self.terminal.mode == GIN:
                step = 10 if int(event.state) & 1 else 1             # with Shift
                dx, dy = {"Left": (-1, 0), "Right": (1, 0), "Up": (0, 1),
                          "Down": (0, -1)}[event.keysym]
                self.terminal.move_crosshair(self.terminal.cross_x + dx * step,
                                             self.terminal.cross_y + dy * step)
            return
        if sys.platform == "darwin" and int(event.state) & 8:       # Command
            return
        if len(event.char) != 1 or ord(event.char) > 0o177:
            return
        code = ord(event.char)
        if self.terminal.page_full and (code >= 0o40 or code == 0o15):
            self.page()                         # as in a pager. Control keys still go through.
        elif self._line.open:
            self.terminal.key(code)

    def _paste(self, _event: tk.Event[tk.Misc]) -> None:
        text = self._root.clipboard_get().replace("\r\n", "\r").replace("\n", "\r")
        self._line.send(text.encode("ascii", "ignore"))

    def _pointed(self, event: tk.Event[tk.Misc]) -> None:
        self.terminal.move_crosshair(round(event.x / self._scale) - BORDER,
                                     HEIGHT + BORDER - round(event.y / self._scale))

    def _clicked(self, event: tk.Event[tk.Misc]) -> None:
        self._wake()
        if self.terminal.mode == GIN:
            self._pointed(event)
            self.terminal.key(0o40)

    def page(self) -> None:
        self.terminal.page()
        self._free_at = time.monotonic() + ERASE_TIME
        self._wake()

    def reset(self) -> None:
        self.terminal.reset()
        self._wake()

    def copy(self) -> None:
        number = 1
        while (path := self._directory / f"tek4010-copy-{number}.svg").exists():
            number += 1
        try:
            path.write_text(hard_copy(list(self.terminal.stored)), encoding="ascii")
        except OSError as error:
            self._notice = f"No copy was made: {error}"
        else:
            self._notice = f"Copy saved as {path}"

    # -- the clock ---------------------------------------------------------------------
    def _tick(self) -> None:
        now = time.monotonic()
        self._line.flush()
        self._take_data(now)
        self._draw(now)
        self._root.after(TICK_MS, self._tick)

    def _take_data(self, now: float) -> None:
        """Take what has come in since the last tick, at the speed of the line."""
        terminal = self.terminal
        self._free_at = max(self._free_at, now - 0.1)
        while self._free_at <= now and not terminal.page_full:
            # One at a time: the byte after an erase stays on the line until it is done.
            data = self._line.receive(1)
            if not data:
                self._free_at = now
                return
            self._last_data = now
            self._free_at += max(self._byte_time, terminal.feed(data[0]))

    def _wake(self) -> None:
        self._last_data = time.monotonic()

    # -- the screen --------------------------------------------------------------------
    def _resized(self, event: tk.Event[tk.Misc]) -> None:
        self._scale = min(event.width / (WIDTH + 2 * BORDER), event.height / (HEIGHT + 2 * BORDER))
        self._clear()
        self._redraw = True                     # what it stored earlier does not glow again

    def _clear(self) -> None:
        self._canvas.delete("all")
        self._glowing.clear()
        self._shown = 0

    def _at(self, x: float, y: float) -> tuple[float, float]:
        return (x + BORDER) * self._scale, (HEIGHT + BORDER - y) * self._scale

    def _draw(self, now: float) -> None:
        terminal, canvas = self.terminal, self._canvas
        if terminal.erasures != self._erasures:
            self._erasures = terminal.erasures
            self._erased_at = now
            self._clear()
        if terminal.bells != self._bells:
            self._bells = terminal.bells
            self._root.bell()
        if terminal.copies != self._copies:
            self._copies = terminal.copies
            self.copy()

        held = terminal.mode == ALPHA and now - self._last_data > HOLD_TIME
        if held != self._held:
            self._held = held
            canvas.itemconfigure("stored", fill=HELD if held else STORED)

        fresh = not self._redraw
        self._redraw = False
        marks = list(terminal.stored)[self._shown:] if len(terminal.stored) > self._shown else []
        for mark in marks:
            item = self._put(mark, WRITING if fresh else HELD if held else STORED)
            if fresh:
                self._glowing.append((now, item))
        self._shown += len(marks)
        while self._glowing and self._glowing[0][0] < now - GLOW_TIME:
            canvas.itemconfigure(self._glowing.pop(0)[1], fill=STORED)

        canvas.configure(bg=_glass_color(now - self._erased_at))
        self._draw_cursor(now)
        self._status.configure(text=self._status_text())

    def _put(self, mark: Mark, color: str) -> int:
        if isinstance(mark, Vector):
            width = max(1.0, 1.3 * self._scale)
            x0, y0 = self._at(mark.x0, mark.y0)
            x1, y1 = self._at(mark.x1, mark.y1)
            if (x0, y0) == (x1, y1):            # a vector to where the beam is makes a dot
                return self._canvas.create_oval(x0 - width, y0 - width, x0 + width, y0 + width,
                                                fill=color, outline="", tags="stored")
            return self._canvas.create_line(x0, y0, x1, y1, fill=color, width=width,
                                            capstyle="round", tags="stored")
        return self._canvas.create_polygon(self._outline(mark), fill=color, outline="",
                                           tags="stored")

    def _outline(self, mark: Character) -> list[tuple[float, float]]:
        """One polygon for all of a character's dots: a rectangle for each run of dots, joined
        by paths that enclose nothing."""
        start = self._at(mark.x, mark.y)
        points = []
        for row, first, last in glyph_runs(mark.code):
            left, right = mark.x + (first - 0.5) * DOT_X, mark.x + (last + 0.5) * DOT_X
            bottom, top = mark.y + (row - 0.5) * DOT_Y, mark.y + (row + 0.5) * DOT_Y
            corner = self._at(left, bottom)
            points += [start, corner, self._at(right, bottom), self._at(right, top),
                       self._at(left, top), corner]
        return points + [start]

    def _draw_cursor(self, now: float) -> None:
        canvas, terminal = self._canvas, self.terminal
        canvas.delete("cursor")
        if not self._line.open:
            return
        if terminal.mode == GIN:
            for ends in (((0, terminal.cross_y), (WIDTH, terminal.cross_y)),
                         ((terminal.cross_x, 0), (terminal.cross_x, HEIGHT))):
                canvas.create_line(self._at(*ends[0]), self._at(*ends[1]), fill=CURSOR,
                                   tags="cursor")
        elif terminal.mode == ALPHA and not self._held and now % CURSOR_PERIOD < CURSOR_PERIOD / 2:
            canvas.create_rectangle(self._at(terminal.x - DOT_X / 2, terminal.y - DOT_Y / 2),
                                    self._at(terminal.x + 4.5 * DOT_X, terminal.y + 6.5 * DOT_Y),
                                    fill=CURSOR, outline="", tags="cursor")

    def _status_text(self) -> str:
        if not self._line.open:
            return "The line has gone dead: the program has ended.  " + self._notice
        if self.terminal.page_full:
            return "The page is full. Press PAGE or the space bar to erase it and go on."
        if self.terminal.mode == GIN:
            return "Move the crosshair with the mouse or the arrow keys, then press a key."
        return self._notice


def _glass_color(since_erase: float) -> str:
    """The flash of an erase: the whole screen is written, and then fades."""
    fade = min(max((since_erase - 0.06) / 0.5, 0.0), 1.0)
    weight = (1 - fade) ** 2
    mixed = (round(int(FLOODED[i:i + 2], 16) * weight + int(GLASS[i:i + 2], 16) * (1 - weight))
             for i in (1, 3, 5))
    return "#" + "".join(f"{value:02x}" for value in mixed)


def run_window(command: Sequence[str], baud: int = DEFAULT_BAUD) -> int:
    """Show the window until it is closed. Returns the exit code of the command."""
    try:
        import tkinter as tk
    except ImportError as error:
        raise SystemExit("The Tektronix 4010 needs tkinter. On Linux install the system's package "
                         "for it, such as python3-tk; on macOS and Windows it is part of "
                         "Python.") from error
    try:
        root = tk.Tk()
    except tk.TclError as error:
        raise SystemExit(f"The Tektronix 4010 needs a screen for its window: {error}") from error
    try:
        line = Line(command)
    except OSError as error:
        raise SystemExit(f"{command[0]} does not start: {error}") from error
    Window(root, line, baud, Path.cwd())
    try:
        root.mainloop()
    finally:
        code = line.close()
    return code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tek4010",
        description="Runs a program on the line of a Tektronix 4010 graphics terminal. For an "
                    "emulator, give it --console raw.")
    parser.add_argument("--baud", type=int, choices=BAUD_RATES, default=DEFAULT_BAUD,
                        help="speed of the line (default: %(default)s)")
    parser.add_argument("command", nargs=argparse.REMAINDER, metavar="COMMAND...")
    args = parser.parse_args(argv)
    if not args.command:
        parser.error("which program should the terminal be connected to?")
    return run_window(args.command, args.baud)


if __name__ == "__main__":
    raise SystemExit(main())
