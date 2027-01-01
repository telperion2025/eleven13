# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
Tektronix 4010 storage-tube graphics terminal (1972), the part without a window.

Tek4010.feed() takes the bytes that the computer sends and Tek4010.key() the keys
that the operator presses. What the tube has stored is in `stored`, in the order in
which it was drawn. pdp11/tek4010_window.py puts it on the host's screen.

The model follows the 4010 Maintenance Manual (070-1183-01), chapter 2, and the
4010 Users Manual (070-1225-00), chapter 3:

- The grid is 1024 x 1024 points with 0,0 at the bottom left. Only the lowest 780
  rows are on the screen.
- Alpha mode writes 35 lines of 74 characters: 14 points a column, 22 a line. A
  line feed on the last line goes to the top again, at the other of two margins:
  the left edge (margin 0) or the middle (margin 1). A line feed at the bottom of
  the second column fills the page, and the terminal is busy until PAGE is pressed.
- GS starts graph mode. An address is up to four bytes, each with five bits of it:
      high Y 01yyyyy   low Y 11yyyyy   high X 01xxxxx   low X 10xxxxx
  Bytes that have not changed may be left out, but low X always comes, and draws.
  A high byte is X if it follows a low Y. The first vector after GS is dark. US or
  CR goes back to alpha mode.
- ESC SUB shows the crosshair (gin mode). The next key sends itself and the
  crosshair's position; ESC ENQ makes the terminal send the position at once.
  Outside gin mode ESC ENQ asks for a status byte and the position of the beam.
- ESC FF erases the screen, ESC ETB makes a hard copy.

The plugs inside the terminal are in their normal positions: a line feed is only a
line feed, CR ends a position report, and a full page makes the terminal busy.

One difference: the keyboard of the real terminal has no lower case.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

WIDTH = 1024            # points across
HEIGHT = 780            # points up that can be seen
COLUMN = 14             # points from one character to the next
LINE = 22               # points from one line to the next
HOME_Y = 767
MARGIN_1 = 512

ENQ, BEL, BS, HT, LF, VT, FF, CR = 0o005, 0o007, 0o010, 0o011, 0o012, 0o013, 0o014, 0o015
ETB, SUB, ESC, GS, US, DEL = 0o027, 0o032, 0o033, 0o035, 0o037, 0o177

# How long the terminal is busy, in seconds
CHARACTER_TIME = 0.0008
VECTOR_TIME = 0.0026
BELL_TIME = 0.2
ERASE_TIME = 0.75
COPY_TIME = 5.0

ALPHA, GRAPH, GIN = "alpha", "graph", "gin"

# In the 5 x 7 character matrix, the distance between dots in points: the matrix is
# 1.8 x 2.7 mm and a point is 0.183 mm.
DOT_X = 2.0
DOT_Y = 2.25

# The 63 characters from "!" to "_". Five columns each, with the top row in bit 0.
_FONT = bytes.fromhex(
    "00005f0000 0007000700 147f147f14 242a7f2a12 2313086462 3649552250 0005030000 001c224100"
    "0041221c00 14083e0814 08083e0808 0050300000 0808080808 0060600000 2010080402 3e5149453e"
    "00427f4000 4261514946 2141454b31 1814127f10 2745454539 3c4a494930 0171090503 3649494936"
    "064949291e 0036360000 0056360000 0814224100 1414141414 0041221408 0201510906 324979413e"
    "7e1111117e 7f49494936 3e41414122 7f4141221c 7f49494941 7f09090901 3e4149497a 7f0808087f"
    "00417f4100 2040413f01 7f08142241 7f40404040 7f020c027f 7f0408107f 3e4141413e 7f09090906"
    "3e4151215e 7f09192946 4649494931 01017f0101 3f4040403f 1f2040201f 3f4038403f 6314081463"
    "0708700807 6151494543 007f414100 0204081020 0041417f00 0402010204 4040404040")


@dataclass(frozen=True)
class Vector:
    x0: int
    y0: int
    x1: int
    y1: int


@dataclass(frozen=True)
class Character:
    """x, y is the bottom left dot of the matrix."""

    x: int
    y: int
    code: int


Mark = Vector | Character


def glyph_runs(code: int) -> list[tuple[int, int, int]]:
    """The rows of dots that make up a character: (row, first column, last column),
    with row 0 at the bottom."""
    columns = _FONT[(code - 0o41) * 5:(code - 0o41) * 5 + 5]
    runs = []
    for row in range(7):
        lit = [bool(column >> (6 - row) & 1) for column in columns] + [False]
        start = None
        for i, on in enumerate(lit):
            if on and start is None:
                start = i
            elif not on and start is not None:
                runs.append((row, start, i - 1))
                start = None
    return runs


class Tek4010:
    def __init__(self, send: Callable[[bytes], None]) -> None:
        self._send = send                   # to the computer
        self.stored: dict[Mark, None] = {}  # a set that keeps its order
        self.erasures = 0
        self.bells = 0
        self.copies = 0
        self.cross_x, self.cross_y = WIDTH // 2, HEIGHT // 2
        self.reset()
        self._high_x = self._high_y = self._low_y = 0

    # -- the keyboard ----------------------------------------------------------------
    def reset(self) -> None:
        """The RESET key: alpha mode, and the cursor to the top left."""
        self.mode = ALPHA
        self.x, self.y = 0, HOME_Y
        self.margin = 0
        self.page_full = False
        self._muted = False       # after a position report, until the computer reacts
        self._dark = False        # the next vector is not drawn
        self._after_low_y = False
        self._escape = False

    def page(self) -> None:
        """The PAGE key: RESET, and the screen is erased."""
        self.reset()
        self.stored.clear()
        self.erasures += 1

    def key(self, code: int) -> None:
        if self.mode == GIN:
            self._report(bytes([code]), self.cross_x, self.cross_y)
        else:
            self._send(bytes([code]))

    def move_crosshair(self, x: int, y: int) -> None:
        """The thumbwheels"""
        self.cross_x = min(max(x, 0), WIDTH - 1)
        self.cross_y = min(max(y, 0), HEIGHT - 1)

    # -- the line from the computer ---------------------------------------------------
    def feed(self, byte: int) -> float:
        """Take one byte. Returns how long the terminal is busy with it, in seconds."""
        byte &= 0o177
        escaped, self._escape = self._escape, False
        if escaped and byte in (ENQ, FF, SUB, ETB):
            return self._escape_sequence(byte)
        if byte < 0o40:
            return self._control(byte)
        if self.mode == GRAPH:
            return self._address(byte)
        if self.mode == GIN or self._muted:
            return 0.0
        return self._write(byte)

    def _escape_sequence(self, byte: int) -> float:
        if byte == FF:
            self.page()
            return ERASE_TIME
        if byte == SUB:
            self.mode = GIN
        elif byte == ETB:
            self._muted = False
            self.copies += 1
            return COPY_TIME
        elif self.mode == GIN:
            self._report(b"", self.cross_x, self.cross_y)
        else:
            # Bit 5 is 0: there is a hard copy unit. Bit 1 is 1: no other device.
            status = 0o41 | (0o10 if self.mode == GRAPH else 0o4) | self.margin << 1
            self._report(bytes([status]), self.x, self.y)
        return 0.0

    def _report(self, first: bytes, x: int, y: int) -> None:
        self._send(first + bytes([0o40 | x >> 5 & 0o37, 0o40 | x & 0o37,
                                  0o40 | y >> 5 & 0o37, 0o40 | y & 0o37, CR]))
        if self.mode != GRAPH:
            # The computer's echo of a report must not be written.
            self.mode = ALPHA
            self._muted = True

    def _control(self, byte: int) -> float:
        if byte == ESC:
            self._escape = True
        elif byte == GS:
            self.mode = GRAPH
            self._dark = True
            self._after_low_y = False
        elif byte == US:
            self._muted = False
            if self.mode == GRAPH:
                self.mode = ALPHA
        elif byte == CR:
            self._muted = False
            self.mode = ALPHA
            self.x = MARGIN_1 if self.margin else 0
        elif byte in (BEL, BS, HT, LF, VT):
            self._muted = False
            if byte == BEL:
                self.bells += 1
                return BELL_TIME
            if byte == BS:
                self.x = (self.x - COLUMN) % WIDTH
            elif byte == HT:
                self._space()
            elif byte == LF:
                self._line_feed()
            else:
                self.y = min(self.y + LINE, HOME_Y)
        return 0.0

    def _write(self, byte: int) -> float:
        if byte >= 0o174:                    # vertical line, closing brace, tilde, rubout
            return 0.0
        if byte >= 0o140:                    # lower case is written as upper case
            byte -= 0o40
        if byte != 0o40:
            self.stored[Character(self.x, self.y, byte)] = None
        self._space()
        return CHARACTER_TIME

    def _space(self) -> None:
        self.x += COLUMN
        if self.x >= WIDTH:
            self.x = MARGIN_1 if self.margin else 0
            self._line_feed()

    def _line_feed(self) -> None:
        self.y -= LINE
        if self.y < 0:
            self.y = HOME_Y
            self.page_full = self.margin == 1
            self.margin ^= 1

    def _address(self, byte: int) -> float:
        bits = byte & 0o37
        if byte < 0o100:
            if self._after_low_y:
                self._high_x = bits
            else:
                self._high_y = bits
            return 0.0
        if byte >= 0o140:
            self._low_y = bits
            self._after_low_y = True
            return 0.0
        x, y = self._high_x << 5 | bits, self._high_y << 5 | self._low_y
        if not self._dark:
            self.stored[Vector(self.x, self.y, x, y)] = None
        self.x, self.y = x, y
        self._dark = False
        self._after_low_y = False
        return VECTOR_TIME


def hard_copy(marks: list[Mark]) -> str:
    """The picture as an SVG file: black on white, as the 4610 hard copy unit made it."""
    vectors = []
    dots = []
    for mark in marks:
        if isinstance(mark, Vector):
            vectors.append(f"M{mark.x0} {HEIGHT - mark.y0}L{mark.x1} {HEIGHT - mark.y1}")
        else:
            for row, first, last in glyph_runs(mark.code):
                dots.append(f"M{mark.x + first * DOT_X:g} {HEIGHT - mark.y - row * DOT_Y:g}"
                            f"h{(last - first) * DOT_X:g}")
    width, height = WIDTH + 40, HEIGHT + 40
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="-20 -20 {width} {height}">\n'
            f'<rect x="-20" y="-20" width="{width}" height="{height}" fill="white"/>\n'
            f'<svg width="{WIDTH}" height="{HEIGHT}" overflow="hidden" fill="none" stroke="black" '
            'stroke-linecap="round">\n'
            f'<path stroke-width="1.5" d="{" ".join(vectors)}"/>\n'
            f'<path stroke-width="2.2" d="{" ".join(dots)}"/>\n'
            '</svg>\n</svg>\n')
