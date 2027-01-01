# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
The window of a DEC VT100 or VT52. The terminal itself is pdp11/graphics/vt100.py;
here are the screen, the keyboard and the speed of the line.

The keys of a PC or a Mac that a VT100 has too do what they do there. F1 to F4 are PF1
to PF4. The numeric keypad is the VT100's keypad, which the screen editors need. For
computers without one, Ctrl with a digit, period, comma, minus or Return does the
same, and so do the buttons of the keypad that KEYPAD shows.

Like tek4010_window.py this imports tkinter late, so that tests can do without it.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from functools import partial
from itertools import groupby
from typing import TYPE_CHECKING

from pdp11.graphics.vt100 import (
    BLINK,
    BOLD,
    COLUMNS,
    REVERSE,
    ROWS,
    SINGLE,
    TALL_BOTTOM,
    TALL_TOP,
    UNDERLINE,
    VT100,
)
from pdp11.serial_line import SecondLine

if TYPE_CHECKING:  # pragma: no cover -- typing only
    import tkinter as tk

DEFAULT_BAUD = 19200           # the fastest that a VT100 can do
TICK_MS = 15
BORDER = 12
MOST_BEHIND = 0.1              # seconds that are made up for when the window was busy

TUBE = "#101416"
NORMAL = "#b9c6c9"
BRIGHT = "#ffffff"
SELECTED = "#35586b"
CASE = "#c9c4b4"
BLINK_PERIOD = 1.0
FONTS = ("Menlo", "DejaVu Sans Mono", "Consolas", "Liberation Mono", "Courier New")
FONT_PIXELS = 17

ARROWS = ("Up", "Down", "Left", "Right")
KEYPAD_SYMBOLS = {"KP_Subtract": "-", "KP_Separator": ",", "KP_Add": ",", "KP_Decimal": ".",
                  "KP_Delete": ".", "KP_Enter": "enter",
                  # what they are without Num Lock
                  "KP_Insert": "0", "KP_End": "1", "KP_Down": "2", "KP_Next": "3", "KP_Left": "4",
                  "KP_Begin": "5", "KP_Right": "6", "KP_Home": "7", "KP_Up": "8", "KP_Prior": "9"}
WITH_CONTROL = {"period": ".", "comma": ",", "minus": "-", "Return": "enter"}
SHIFT, CONTROL, COMMAND, MAC_KEYPAD = 1, 4, 8, 0x20

# Line drawing characters: which ways the lines go from the middle, so that they meet
# those of the next cells. The scan lines are at a height from 0 to 1.
JOINTS = {"┘": "ul", "┐": "dl", "┌": "dr", "└": "ur", "┼": "udlr", "─": "lr", "├": "udr",
          "┤": "udl", "┴": "ulr", "┬": "dlr", "│": "ud"}
SCAN_LINES = {"⎺": 0.1, "⎻": 0.3, "⎼": 0.7, "⎽": 0.9}


def keypad_key(symbol: str, state: int, mac: bool = sys.platform == "darwin") -> str | None:
    """The key of the VT100's numeric keypad for a key of the host's keyboard"""
    if symbol in ("F1", "F2", "F3", "F4"):
        return "pf" + symbol[1]
    if symbol.startswith("KP_"):
        return KEYPAD_SYMBOLS.get(symbol, symbol[3:] if symbol[3:].isdigit() else None)
    if state & CONTROL or mac and state & MAC_KEYPAD:
        if len(symbol) == 1 and symbol.isdigit():
            return symbol
        return WITH_CONTROL.get(symbol)
    return None


class Window:
    def __init__(self, root: tk.Tk | tk.Toplevel, line: SecondLine, baud: int = DEFAULT_BAUD,
                 vt52: bool = False, widest: int | None = None) -> None:
        import tkinter as tk
        from tkinter import font

        self._root = root
        self._line = line
        self._byte_time = 10 / baud
        self._free_at = time.monotonic()
        self._bells = 0
        self._columns = COLUMNS
        self._reverse_screen = False
        self._cursor_shown: object = None
        self._selection: tuple[int, int] | None = None      # as positions: row * columns + column
        self.terminal = VT100(line.send, vt52)

        installed = set(font.families(root))
        family = next((name for name in FONTS if name in installed), "Courier")
        self._font = font.Font(root=root, family=family, size=-FONT_PIXELS)
        self._big_font = font.Font(root=root, family=family, size=-2 * FONT_PIXELS)
        room = min(widest or root.winfo_screenwidth() - 40, root.winfo_screenwidth() - 40)
        self._fit(room, min(root.winfo_screenheight() - 160, 700), FONT_PIXELS)

        root.title("VT52" if vt52 else "VT100")
        root.configure(bg=CASE)
        self.bar = tk.Frame(root, bg=CASE)
        self.bar.pack(side=tk.BOTTOM, fill=tk.X)
        self._keypad = self._make_keypad()
        self.add_button("Keypad", self._toggle_keypad)
        self._canvas = tk.Canvas(root, width=round(COLUMNS * self._cell_width) + 2 * BORDER,
                                 height=ROWS * self._cell_height + 2 * BORDER, bg=TUBE,
                                 highlightthickness=0)
        self._canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._canvas.bind("<Configure>", self._resized)
        self._canvas.bind("<Button-1>", self._start_selection)
        self._canvas.bind("<B1-Motion>", self._extend_selection)
        self._canvas.bind("<ButtonRelease-1>", self._copy_selection)
        root.bind("<Key>", self._key)
        root.bind("<<Paste>>", self._paste)
        root.focus_force()
        root.after(TICK_MS, self._tick)

    def add_button(self, text: str, command: Callable[[], object]) -> None:
        import tkinter as tk
        tk.Button(self.bar, text=text, command=command, takefocus=0,
                  highlightbackground=CASE).pack(side=tk.LEFT, padx=4, pady=4)

    # -- the keypad --------------------------------------------------------------------
    def _make_keypad(self) -> tk.Frame:
        import tkinter as tk
        frame = tk.Frame(self._root, bg=CASE, padx=8, pady=8)
        rows = (("↑", "↓", "←", "→"), ("PF1", "PF2", "PF3", "PF4"), "789-", "456,", "123")
        for row, names in enumerate(rows):
            for column, name in enumerate(names):
                self._put_key(frame, name).grid(row=row, column=column, sticky="nsew")
        self._put_key(frame, "0").grid(row=5, column=0, columnspan=2, sticky="nsew")
        self._put_key(frame, ".").grid(row=5, column=2, sticky="nsew")
        self._put_key(frame, "Enter").grid(row=4, column=3, rowspan=2, sticky="nsew")
        return frame

    def _put_key(self, frame: tk.Frame, name: str) -> tk.Button:
        import tkinter as tk
        if name in "↑↓←→":
            command = partial(self.terminal.arrow, {"↑": "up", "↓": "down", "←": "left",
                                                    "→": "right"}[name])
        else:
            command = partial(self.terminal.keypad, name.lower())
        return tk.Button(frame, text=name, command=command, takefocus=0, width=3, height=2,
                         highlightbackground=CASE)

    def _toggle_keypad(self) -> None:
        import tkinter as tk
        if self._keypad.winfo_ismapped():
            self._keypad.pack_forget()
        else:
            self._keypad.pack(side=tk.RIGHT, fill=tk.Y, before=self._canvas)

    # -- the keyboard ------------------------------------------------------------------
    def _key(self, event: tk.Event[tk.Misc]) -> None:
        state, symbol = int(event.state), event.keysym
        if sys.platform == "darwin" and state & COMMAND:
            return
        name = keypad_key(symbol, state)
        if symbol in ARROWS:
            self.terminal.arrow(symbol.lower())
        elif name is not None:
            self.terminal.keypad(name)
        elif symbol in ("BackSpace", "Delete"):
            self.terminal.key(0o177)
        elif len(event.char) == 1 and ord(event.char) <= 0o177:
            self.terminal.key(ord(event.char))

    def _paste(self, _event: tk.Event[tk.Misc]) -> None:
        import tkinter as tk
        try:
            text = self._root.clipboard_get()
        except tk.TclError:                     # there is no text on the clipboard
            return
        text = text.replace("\r\n", "\r").replace("\n", "\r")
        self._line.send(text.encode("ascii", "ignore"))

    # -- the mouse: what is selected is copied ---------------------------------------------
    def _position(self, event: tk.Event[tk.Misc]) -> int:
        row = min(max(int((event.y - self._top) // self._cell_height), 0), ROWS - 1)
        column = min(max(round((event.x - self._left) / self._cell_width), 0), self._columns)
        return row * self._columns + column

    def _start_selection(self, event: tk.Event[tk.Misc]) -> None:
        self._selection = (self._position(event),) * 2
        self._draw_selection()

    def _extend_selection(self, event: tk.Event[tk.Misc]) -> None:
        if self._selection is not None:
            self._selection = self._selection[0], self._position(event)
            self._draw_selection()

    def _copy_selection(self, _event: tk.Event[tk.Misc]) -> None:
        lines = [self.terminal.rows[row][first:last] for row, first, last in self._selected()]
        text = "\n".join("".join(character for character, _ in line).rstrip() for line in lines)
        if text:
            self._root.clipboard_clear()
            self._root.clipboard_append(text)

    def _selected(self) -> list[tuple[int, int, int]]:
        """Row, first column and the column after the last, for each row in the selection"""
        if self._selection is None:
            return []
        begin, end = sorted(self._selection)
        width = self._columns
        return [(row, max(begin - row * width, 0), min(end - row * width, width))
                for row in range(begin // width, ROWS) if begin < end and row * width < end]

    def _draw_selection(self) -> None:
        self._canvas.delete("selection")
        for row, first, last in self._selected():
            self._canvas.create_rectangle(*self._at(row, first), *self._at(row + 1, last),
                                          fill=SELECTED, outline="", tags="selection")
        self._canvas.tag_lower("selection")

    # -- the clock ---------------------------------------------------------------------
    def _tick(self) -> None:
        now = time.monotonic()
        self._line.flush()
        self._free_at = max(self._free_at, now - MOST_BEHIND)
        count = int((now - self._free_at) / self._byte_time)
        if count:
            data = self._line.receive(count)
            for byte in data:
                self.terminal.feed(byte)
            # Without data the time has passed; with less than there was time for, too.
            self._free_at = self._free_at + count * self._byte_time if len(data) == count else now
        self._draw(now)
        self._root.after(TICK_MS, self._tick)

    # -- the screen --------------------------------------------------------------------
    def _fit(self, width: float, height: float, most: int = 200) -> None:
        """Take the largest font, up to `most` pixels, that a window of this size has room for."""
        def try_size(pixels: int) -> bool:
            self._font.configure(size=-pixels)
            self._cell_width = self._font.measure("M" * 80) / 80
            self._cell_height = self._font.metrics("linespace")
            return (self._columns * self._cell_width + 2 * BORDER <= width
                    and ROWS * self._cell_height + 2 * BORDER <= height)

        fits, too_large = 5, most + 1
        while too_large - fits > 1:
            middle = (fits + too_large) // 2
            if try_size(middle):
                fits = middle
            else:
                too_large = middle
        try_size(fits)
        self._big_font.configure(size=-2 * fits)
        self._left = max((width - self._columns * self._cell_width) / 2, 0)
        self._top = max((height - ROWS * self._cell_height) / 2, 0)

    def _resized(self, _event: tk.Event[tk.Misc] | None = None) -> None:
        self._fit(self._canvas.winfo_width(), self._canvas.winfo_height())
        self._selection = None
        self._canvas.delete("all")
        self._cursor_shown = None
        self.terminal.changed.update(range(ROWS))

    def _at(self, row: float, column: float) -> tuple[float, float]:
        return self._left + column * self._cell_width, self._top + row * self._cell_height

    def _draw(self, now: float) -> None:
        terminal, canvas = self.terminal, self._canvas
        if terminal.bells != self._bells:
            self._bells = terminal.bells
            self._root.bell()
        if terminal.columns != self._columns:
            self._columns = terminal.columns
            self._resized()
        if terminal.reverse_screen != self._reverse_screen:
            self._reverse_screen = terminal.reverse_screen
            canvas.configure(bg=NORMAL if self._reverse_screen else TUBE)
        if terminal.changed:
            if self._selection is not None:
                self._selection = None
                self._draw_selection()
            for row in terminal.changed:
                self._draw_row(row)
            terminal.changed.clear()
        lit = now % BLINK_PERIOD < BLINK_PERIOD / 2
        canvas.itemconfigure("blink", state="normal" if lit else "hidden")
        self._draw_cursor(lit)

    def _draw_row(self, row: int) -> None:
        canvas, tag = self._canvas, f"row{row}"
        canvas.delete(tag)
        shape = self.terminal.shapes[row]
        if shape == TALL_BOTTOM and row and self.terminal.shapes[row - 1] == TALL_TOP:
            return                              # the row above has drawn both halves
        column = 0
        for (attributes, drawn), group in groupby(
                self.terminal.rows[row], lambda cell: (cell[1], cell[0] in JOINTS
                                                       or cell[0] in SCAN_LINES)):
            text = "".join(character for character, _ in group)
            if attributes or not text.isspace():
                self._draw_run(row, column, text, attributes, shape, drawn)
            column += len(text)

    def _colors(self, attributes: int) -> tuple[str, str]:
        ink = BRIGHT if attributes & BOLD else NORMAL
        reverse = bool(attributes & REVERSE) != self._reverse_screen
        return (TUBE, ink) if reverse else (ink, TUBE)

    def _draw_run(self, row: int, column: int, text: str, attributes: int, shape: int,
                  drawn: bool) -> None:
        canvas = self._canvas
        ink, paper = self._colors(attributes)
        step = 1 if shape == SINGLE else 2
        rows = 2 if shape == TALL_TOP else 1
        end = column + len(text)
        tags = (f"row{row}",)
        if attributes & REVERSE:
            canvas.create_rectangle(*self._at(row, column * step),
                                    *self._at(row + rows, end * step), fill=paper,
                                    outline="", tags=tags)
        if attributes & BLINK:
            tags += ("blink",)
        if drawn:
            for place, character in enumerate(text, column):
                self._draw_lines(row, place * step, step, rows, character, ink, tags)
        elif shape == SINGLE:
            canvas.create_text(*self._at(row, column), text=text.rstrip(), anchor="nw", fill=ink,
                               font=self._font, tags=tags)
        else:
            for place, character in enumerate(text, column):
                if character != " ":
                    canvas.create_text(*self._at(row, place * step), text=character, anchor="nw",
                                       font=self._big_font if rows == 2 else self._font,
                                       fill=ink, tags=tags)
        if attributes & UNDERLINE:
            canvas.create_line(*self._at(row + rows - 0.08, column * step),
                               *self._at(row + rows - 0.08, end * step), fill=ink, tags=tags)

    def _draw_lines(self, row: int, column: int, width: int, height: int, character: str,
                    ink: str, tags: tuple[str, ...]) -> None:
        middle = row + height * SCAN_LINES.get(character, 0.5)
        center = column + width / 2
        ends = {"u": (row, center), "d": (row + height, center), "l": (middle, column),
                "r": (middle, column + width)}
        for way in JOINTS.get(character, "lr"):
            self._canvas.create_line(*self._at(middle, center), *self._at(*ends[way]), fill=ink,
                                     width=max(1, round(self._cell_height / 14)), tags=tags)

    def _draw_cursor(self, lit: bool) -> None:
        terminal, canvas = self.terminal, self._canvas
        cursor = terminal.cursor
        row, column = cursor.row, cursor.column
        character, attributes = terminal.rows[row][column]
        wanted = (row, column, character, attributes, self._reverse_screen,
                  lit and self._line.open)
        if wanted == self._cursor_shown:
            return
        self._cursor_shown = wanted
        canvas.delete("cursor")
        if not (lit and self._line.open):
            return
        step = 1 if terminal.shapes[row] == SINGLE else 2
        ink, paper = self._colors(attributes)
        top = row + 0.88 if terminal.vt52 else row          # a VT52 underlines
        canvas.create_rectangle(*self._at(top, column * step),
                                *self._at(row + 1, (column + 1) * step), fill=ink,
                                outline="", tags="cursor")
        if character != " " and not terminal.vt52:
            canvas.create_text(*self._at(row, column * step), text=character, anchor="nw",
                               font=self._font, fill=paper, tags="cursor")
