# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
DEC VT100 (1978), and the VT52 (1975) that it can also be: the terminal itself,
without its window (spec §8). Like tek4010.py it knows nothing about the host:
feed() takes what the computer sends, and what the terminal sends goes to `send`.

The screen is `rows`: 24 lists of 80 (or 132) cells, and a cell is a character with
its attributes. The line-drawing and other special characters are stored as the
Unicode characters that look like them. `changed` holds the numbers of the rows that
have changed since the window last emptied it.

What a VT100 has and this one ignores: smooth scroll, automatic repeat, interlace,
the answerback message, the lamps L1 to L4, and printing. XON and XOFF are not
needed, because the line waits for the terminal.

A VT100 can behave as a VT52 (ESC [ ? 2 l). `vt52=True` makes it a real one, which
says so when it is asked, does not start a new line by itself, and cannot become a
VT100.

References: DEC, VT100 User Guide (EK-VT100-UG); DECscope User's Manual (EK-VT5X-OP).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

ROWS = 24
COLUMNS = 80
WIDE_COLUMNS = 132

BOLD = 1
UNDERLINE = 2
BLINK = 4
REVERSE = 8

BEL, BS, HT, LF, VT, FF, CR, SO, SI, CAN, SUB, ESC, DEL = (
    0o7, 0o10, 0o11, 0o12, 0o13, 0o14, 0o15, 0o16, 0o17, 0o30, 0o32, 0o33, 0o177)

Cell = tuple[str, int]
BLANK: Cell = (" ", 0)

# What a row looks like (ESC # 3 to 6)
SINGLE, TALL_TOP, TALL_BOTTOM, WIDE = range(4)

# Characters 137 to 176 (octal) of the special graphics set
SPECIAL = dict(zip(range(0o137, 0o177),
                   " ◆▒␉␌␍␊°±␤␋┘┐┌└┼⎺⎻─⎼⎽├┤┴┬│≤≥π≠£·", strict=True))
VT52_SPECIAL = {ord("f"): "°", ord("g"): "±", ord("h"): "→", ord("i"): "…", ord("j"): "÷",
                ord("k"): "↓"}
UK = {ord("#"): "£"}
CHARACTER_SETS: dict[str, dict[int, str]] = {"A": UK, "B": {}, "0": SPECIAL, "1": {}, "2": SPECIAL}

ARROWS = {"up": "A", "down": "B", "right": "C", "left": "D"}
FUNCTION_KEYS = {"pf1": "P", "pf2": "Q", "pf3": "R", "pf4": "S"}
KEYPAD = {"0": "p", "1": "q", "2": "r", "3": "s", "4": "t", "5": "u", "6": "v", "7": "w",
          "8": "x", "9": "y", "-": "m", ",": "l", ".": "n", "enter": "M"}


@dataclass
class Cursor:
    row: int = 0
    column: int = 0
    attributes: int = 0
    origin: bool = False            # rows count from the top of the scrolling region
    shifted: bool = False           # G1 is in use, not G0
    sets: tuple[str, str] = ("B", "B")


class VT100:
    def __init__(self, send: Callable[[bytes], None], vt52: bool = False) -> None:
        self._send = send
        self.vt52 = vt52
        self.bells = 0
        self.changed: set[int] = set()
        self.reset()

    def reset(self) -> None:
        """As after switching it on (ESC c)"""
        self.ansi = not self.vt52
        self.columns = COLUMNS
        self.autowrap = not self.vt52
        self.reverse_screen = False
        self.newline = False                    # LF also returns, and Return also sends LF
        self.application_arrows = False
        self.application_keypad = False
        self._vt52_graphics = False
        self.cursor = Cursor()
        self._saved = Cursor()
        self._wrap = False                      # the next character starts a new line
        self._state = ""                        # what has come of an unfinished sequence
        self._clear_screen()

    def _clear_screen(self) -> None:
        self.rows: list[list[Cell]] = [[BLANK] * self.columns for _ in range(ROWS)]
        self.shapes = [SINGLE] * ROWS
        self.top, self.bottom = 0, ROWS - 1     # the scrolling region
        self.tabs = set(range(8, self.columns, 8))
        self.changed.update(range(ROWS))

    def text(self) -> list[str]:
        """The rows as text, without blanks at the end"""
        return ["".join(character for character, _ in row).rstrip() for row in self.rows]

    # -- the keyboard ----------------------------------------------------------------
    def key(self, code: int) -> None:
        """A key that sends one character"""
        self._send(b"\r\n" if code == CR and self.newline else bytes([code]))

    def arrow(self, name: str) -> None:
        prefix = "\033" if not self.ansi else "\033O" if self.application_arrows else "\033["
        self._send((prefix + ARROWS[name]).encode())

    def keypad(self, name: str) -> None:
        """A key of the numeric keypad: 0 to 9 - , . enter pf1 pf2 pf3 pf4"""
        if name in FUNCTION_KEYS:
            self._send((("\033O" if self.ansi else "\033") + FUNCTION_KEYS[name]).encode())
        elif self.application_keypad:
            self._send((("\033O" if self.ansi else "\033?") + KEYPAD[name]).encode())
        elif name == "enter":
            self.key(CR)
        else:
            self._send(name.encode())

    # -- the line --------------------------------------------------------------------
    def feed(self, byte: int) -> None:
        """One character from the computer"""
        byte &= 0o177
        if byte < 0o40:
            self._control(byte)             # also in the middle of a sequence
        elif self._state:
            self._state += chr(byte)
            self._sequence()
        elif byte != DEL:
            self._write(byte)

    def _control(self, byte: int) -> None:
        cursor = self.cursor
        if byte == ESC:
            self._state = "\033"
        elif byte in (CAN, SUB):
            if self._state:
                self._state = ""
                self._put("▒")
        elif byte == BEL:
            self.bells += 1
        elif byte == BS:
            self._go(cursor.row, cursor.column - 1)
        elif byte == HT:
            ahead = [stop for stop in self.tabs if stop > cursor.column]
            self._go(cursor.row, min(ahead, default=self.columns - 1))
        elif byte == LF or byte in (VT, FF) and not self.vt52:
            self._index()
            if self.newline:
                cursor.column = 0
        elif byte == CR:
            self._go(cursor.row, 0)
        elif byte in (SO, SI) and not self.vt52:
            cursor.shifted = byte == SO

    def _write(self, byte: int) -> None:
        cursor = self.cursor
        if self.ansi:
            special = CHARACTER_SETS[cursor.sets[cursor.shifted]]
        elif self.vt52:
            special = VT52_SPECIAL if self._vt52_graphics else {}
        else:
            special = SPECIAL if self._vt52_graphics else {}
        self._put(special.get(byte, chr(byte)))

    def _put(self, character: str) -> None:
        cursor = self.cursor
        if self._wrap:
            cursor.column = 0
            self._index()
        self.rows[cursor.row][cursor.column] = (character, cursor.attributes)
        self.changed.add(cursor.row)
        if cursor.column < self._width(cursor.row) - 1:
            cursor.column += 1
        else:
            self._wrap = self.autowrap      # it stays there until another one comes

    # -- the cursor ------------------------------------------------------------------
    def _width(self, row: int) -> int:
        return self.columns if self.shapes[row] == SINGLE else self.columns // 2

    def _go(self, row: int, column: int) -> None:
        self.cursor.row = min(max(row, 0), ROWS - 1)
        self.cursor.column = min(max(column, 0), self._width(self.cursor.row) - 1)
        self._wrap = False

    def _go_to(self, row: int, column: int) -> None:
        """To an address that counts from the scrolling region, if that has been asked for"""
        if self.cursor.origin:
            row = min(row + self.top, self.bottom)
        self._go(row, column)

    def _move_rows(self, count: int) -> None:
        """Up or down. The edge of the scrolling region stops it."""
        row = self.cursor.row
        first = self.top if row >= self.top else 0
        last = self.bottom if row <= self.bottom else ROWS - 1
        self._go(min(max(row + count, first), last), self.cursor.column)

    def _index(self) -> None:
        if self.cursor.row == self.bottom:
            self._scroll(self.top, self.bottom)
        elif self.cursor.row < ROWS - 1:
            self.cursor.row += 1
        self._go(self.cursor.row, self.cursor.column)

    def _reverse_index(self) -> None:
        if self.cursor.row == self.top:
            self._scroll(self.bottom, self.top)
        elif self.cursor.row > 0:
            self.cursor.row -= 1
        self._go(self.cursor.row, self.cursor.column)

    def _scroll(self, out: int, into: int) -> None:
        """Take row `out` away, and put an empty one in as row `into`."""
        del self.rows[out], self.shapes[out]
        self.rows.insert(into, [BLANK] * self.columns)
        self.shapes.insert(into, SINGLE)
        self.changed.update(range(min(out, into), max(out, into) + 1))

    # -- erasing ---------------------------------------------------------------------
    def _erase_in_row(self, row: int, first: int, last: int) -> None:
        self.rows[row][first:last + 1] = [BLANK] * (last + 1 - first)
        self.changed.add(row)

    def _erase_line(self, how: int) -> None:
        """0: from the cursor on, 1: up to the cursor, 2: all of it"""
        column = self.cursor.column
        if how <= 2:
            self._erase_in_row(self.cursor.row, column if how == 0 else 0,
                               column if how == 1 else self.columns - 1)
        self._wrap = False

    def _erase_screen(self, how: int) -> None:
        if how > 2:
            return
        row = self.cursor.row
        for other in {0: range(row + 1, ROWS), 1: range(row), 2: range(ROWS)}[how]:
            self._erase_in_row(other, 0, self.columns - 1)
            self.shapes[other] = SINGLE
        if how != 2:
            self._erase_line(how)
        self._wrap = False

    # -- escape sequences --------------------------------------------------------------
    def _sequence(self) -> None:
        """Act on the sequence in _state if it is complete."""
        body, last = self._state[1:-1], self._state[-1]
        if not self.ansi:
            if body[:1] == "Y":
                if len(body) < 2:
                    return
                row = ord(body[1]) - 0o40
                self._go(row if row < ROWS else self.cursor.row, ord(last) - 0o40)
            elif last == "Y":
                return
            else:
                self._vt52_sequence(last)
        elif body[:1] == "[":
            if not "@" <= last <= "~":
                return
            self._ansi_sequence(body[1:], last)
        elif last == "[" or " " <= last <= "/":
            return
        else:
            self._short_sequence(body, last)
        self._state = ""

    def _vt52_sequence(self, last: str) -> None:
        cursor = self.cursor
        if last in "ABCD":
            self._step(last, 1)
        elif last == "F":
            self._vt52_graphics = True
        elif last == "G":
            self._vt52_graphics = False
        elif last == "H":
            self._go(0, 0)
        elif last == "I":
            self._reverse_index()
        elif last == "J":
            self._erase_screen(0)
        elif last == "K":
            self._erase_line(0)
        elif last == "Z":
            self._send(b"\033/K" if self.vt52 else b"\033/Z")
        elif last in "=>":
            self.application_keypad = last == "="
        elif last == "<" and not self.vt52:
            self.ansi = True
            cursor.sets, cursor.shifted = ("B", "B"), False

    def _step(self, direction: str, count: int) -> None:
        if direction in "AB":
            self._move_rows(count if direction == "B" else -count)
        else:
            self._go(self.cursor.row, self.cursor.column + (count if direction == "C" else -count))

    def _short_sequence(self, body: str, last: str) -> None:
        cursor = self.cursor
        if body in ("(", ")"):
            if last in CHARACTER_SETS:
                sets = cursor.sets
                cursor.sets = (last, sets[1]) if body == "(" else (sets[0], last)
        elif body == "#":
            self._shape(last)
        elif body:
            pass
        elif last == "D":
            self._index()
        elif last == "E":
            cursor.column = 0
            self._index()
        elif last == "M":
            self._reverse_index()
        elif last == "H":
            self.tabs.add(cursor.column)
        elif last == "7":
            self._saved = replace(cursor)
        elif last == "8":
            self.cursor = replace(self._saved)
            self._go(self.cursor.row, self.cursor.column)
        elif last in "=>":
            self.application_keypad = last == "="
        elif last == "Z":
            self._identify()
        elif last == "c":
            self.reset()

    def _identify(self) -> None:
        self._send(b"\033[?1;2c")               # a VT100 with the advanced video option

    def _shape(self, last: str) -> None:
        row = self.cursor.row
        shapes = {"3": TALL_TOP, "4": TALL_BOTTOM, "5": SINGLE, "6": WIDE}
        if last in shapes:
            self.shapes[row] = shapes[last]
            if self.shapes[row] != SINGLE:
                self._erase_in_row(row, self.columns // 2, self.columns - 1)
            self.changed.add(row)
            self._go(row, self.cursor.column)
        elif last == "8":                       # for adjusting the screen
            self.rows = [[("E", 0)] * self.columns for _ in range(ROWS)]
            self.shapes = [SINGLE] * ROWS
            self.changed.update(range(ROWS))
            self._go(0, 0)

    def _ansi_sequence(self, text: str, last: str) -> None:
        private = text[:1] == "?"
        fields = text[private:].split(";")
        if not all(field == "" or field.isdigit() for field in fields):
            return
        numbers = [int(field or "0") for field in fields]
        first = numbers[0]
        cursor = self.cursor
        if private:
            if last in "hl":
                for number in numbers:
                    self._set_mode(number, last == "h")
        elif last in "ABCD":
            self._step(last, max(first, 1))
        elif last in "Hf":
            self._go_to(max(first, 1) - 1, max((numbers + [1])[1], 1) - 1)
        elif last == "J":
            self._erase_screen(first)
        elif last == "K":
            self._erase_line(first)
        elif last == "m":
            for number in numbers:
                self._set_attribute(number)
        elif last == "r":
            top = max(first, 1) - 1
            bottom = min((numbers + [0])[1] or ROWS, ROWS) - 1
            if top < bottom:
                self.top, self.bottom = top, bottom
                self._go_to(0, 0)
        elif last == "g":
            if first == 0:
                self.tabs.discard(cursor.column)
            elif first == 3:
                self.tabs.clear()
        elif last in "hl":
            if 20 in numbers:
                self.newline = last == "h"
        elif last == "n":
            if first == 5:
                self._send(b"\033[0n")
            elif first == 6:
                row = cursor.row - (self.top if cursor.origin else 0)
                self._send(f"\033[{row + 1};{cursor.column + 1}R".encode())
        elif last == "c":
            if first == 0:
                self._identify()
        elif last == "x":
            if first <= 1:                      # no parity, 8 bits, 19200 baud
                self._send(f"\033[{first + 2};1;1;120;120;1;0x".encode())

    def _set_attribute(self, number: int) -> None:
        cursor = self.cursor
        if number == 0:
            cursor.attributes = 0
        else:
            cursor.attributes |= {1: BOLD, 4: UNDERLINE, 5: BLINK, 7: REVERSE}.get(number, 0)

    def _set_mode(self, number: int, on: bool) -> None:
        if number == 1:
            self.application_arrows = on
        elif number == 2 and not on:
            self.ansi = False
            self._vt52_graphics = False
        elif number == 3:
            self.columns = WIDE_COLUMNS if on else COLUMNS
            self._clear_screen()
            self._go(0, 0)
        elif number == 5:
            self.reverse_screen = on
            self.changed.update(range(ROWS))
        elif number == 6:
            self.cursor.origin = on
            self._go_to(0, 0)
        elif number == 7:
            self.autowrap = on
            self._wrap = self._wrap and on
