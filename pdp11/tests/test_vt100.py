# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""The VT100 and VT52 without their window (graphics/vt100.py), and the keys of the window."""

from __future__ import annotations

import pytest

from pdp11.graphics.vt100 import (
    BLINK,
    BOLD,
    REVERSE,
    ROWS,
    SINGLE,
    TALL_BOTTOM,
    TALL_TOP,
    UNDERLINE,
    VT100,
)
from pdp11.vt100_window import keypad_key


class Terminal(VT100):
    """A VT100 that keeps what it sends"""

    def __init__(self, vt52: bool = False) -> None:
        self.sent = b""
        super().__init__(self.keep, vt52)

    def keep(self, data: bytes) -> None:
        self.sent += data

    def show(self, text: str) -> Terminal:
        for character in text:
            self.feed(ord(character))
        return self

    @property
    def at(self) -> tuple[int, int]:
        return self.cursor.row, self.cursor.column


def screen(*lines: str) -> list[str]:
    return [*lines, *[""] * (ROWS - len(lines))]


# -- text and scrolling --------------------------------------------------------------

def test_text_and_control_characters() -> None:
    terminal = Terminal().show("ONE\r\nTWO\b\bX\tY\7\0\x7f")
    assert terminal.text() == screen("ONE", "TXO     Y")
    assert terminal.bells == 1
    assert terminal.changed == set(range(ROWS))        # nobody has drawn it yet


def test_a_line_that_is_full_continues_when_the_next_character_comes() -> None:
    terminal = Terminal().show("A" * 80)
    assert terminal.at == (0, 79)
    terminal.show("\r\nB")                              # so this is not an empty line
    assert terminal.text()[:2] == ["A" * 80, "B"]
    terminal.show("\033[1;80HCD")
    assert terminal.text()[:2] == ["A" * 79 + "C", "D"]
    terminal.show("\033[?7l\033[1;80HEF")
    assert terminal.text()[:2] == ["A" * 79 + "F", "D"]


def test_the_screen_scrolls_at_the_bottom() -> None:
    terminal = Terminal().show("\r\n".join(str(n) for n in range(30)))
    assert terminal.text() == [str(n) for n in range(6, 30)]


def test_a_scrolling_region() -> None:
    terminal = Terminal().show("\r\n".join("ABCDEFGH")).show("\033[3;5r")
    assert terminal.at == (0, 0)
    terminal.show("\033[5;1H\n")
    assert terminal.text()[:8] == ["A", "B", "D", "E", "", "F", "G", "H"]
    terminal.show("\033[3;1H\033M")
    assert terminal.text()[:8] == ["A", "B", "", "D", "E", "F", "G", "H"]
    terminal.show("\033[?6h")                           # rows count from the region
    assert terminal.at == (2, 0)
    terminal.show("\033[9;4H\033[6n")
    assert terminal.at == (4, 3) and terminal.sent == b"\033[3;4R"
    terminal.show("\033[?6l\033[4;1H\033[9A")
    assert terminal.at == (2, 0)                        # the region's edge stops it
    terminal.show("\033[24;1H\n")
    assert terminal.at == (23, 0) and terminal.text()[0] == "A"


# -- control sequences -----------------------------------------------------------------

def test_moving_the_cursor() -> None:
    terminal = Terminal()
    for sequence, at in (("\033[5;10H", (4, 9)), ("\033[2A", (2, 9)), ("\033[B", (3, 9)),
                         ("\033[0C", (3, 10)), ("\033[4D", (3, 6)), ("\033[99;99f", (23, 79)),
                         ("\033[H", (0, 0)), ("\033[;7H", (0, 6)), ("\033D", (1, 6)),
                         ("\033E", (2, 0)), ("\033M", (1, 0))):
        assert terminal.show(sequence).at == at, repr(sequence)


@pytest.mark.parametrize(("sequence", "lines"), [
    ("\033[K", ["AAAA", "BB", "CCCC"]),
    ("\033[1K", ["AAAA", "   B", "CCCC"]),
    ("\033[2K", ["AAAA", "", "CCCC"]),
    ("\033[J", ["AAAA", "BB", ""]),
    ("\033[1J", ["", "   B", "CCCC"]),
    ("\033[2J", ["", "", ""]),
])
def test_erasing(sequence: str, lines: list[str]) -> None:
    terminal = Terminal().show("AAAA\r\nBBBB\r\nCCCC\033[2;3H" + sequence)
    assert terminal.text()[:3] == lines
    assert terminal.at == (1, 2)


def test_attributes() -> None:
    terminal = Terminal().show("\033[1;4mA\033[5;7mB\033[mC\033[7mD")
    assert terminal.rows[0][:5] == [("A", BOLD | UNDERLINE),
                                    ("B", BOLD | UNDERLINE | BLINK | REVERSE),
                                    ("C", 0), ("D", REVERSE), (" ", 0)]


def test_saving_the_cursor() -> None:
    terminal = Terminal().show("\033[4;5H\033[1m\033(0\0337\033[H\033[m\033(BA\0338q")
    assert terminal.at == (3, 5) and terminal.rows[3][4] == ("─", BOLD)


def test_line_drawing() -> None:
    terminal = Terminal().show("\033(0lqk\033(B\016lqk\017 \033)0\016x\017x")
    assert terminal.text()[0] == "┌─┐lqk │x"


def test_control_characters_act_inside_a_sequence() -> None:
    terminal = Terminal().show("ABC\033[1\r;3\nHX")
    assert terminal.text()[:2] == ["ABX", ""]
    assert Terminal().show("\033[3\033[2CX").text()[0] == "  X"          # a new one begins
    assert Terminal().show("\033[3\030X").text()[0] == "▒X"               # cancelled


def test_what_it_does_not_know_is_not_shown() -> None:
    text = "\033[?4h\033[?99l\033[3q\033[5i\033[>c\033[1:2m\033[ q\033#9\033(Z\033%G\033[4hA"
    assert Terminal().show(text).text()[0] == "A"


def test_tabs() -> None:
    terminal = Terminal().show("\033[3g\033[1;5H\033H\r\tA\t")
    assert terminal.text()[0] == "    A" and terminal.at == (0, 79)


def test_modes() -> None:
    terminal = Terminal().show("\033[20hA\nB\033[?5h")
    assert terminal.text()[:2] == ["A", "B"] and terminal.reverse_screen
    terminal.key(0o15)
    assert terminal.sent == b"\r\n"
    terminal.show("\033[?3h")
    assert terminal.columns == 132 and terminal.text() == screen()
    terminal.show("\033[1;132HX\033c")
    assert terminal.columns == 80 and not terminal.newline and not terminal.reverse_screen


def test_large_characters() -> None:
    terminal = Terminal().show("A" * 80 + "\r\033#3B\r\n\033#4\033[99C")
    assert terminal.shapes[:3] == [TALL_TOP, TALL_BOTTOM, SINGLE]
    assert terminal.text()[0] == "B" + "A" * 39 and terminal.at == (1, 39)
    terminal.show("\033[2J")
    assert terminal.shapes[0] == SINGLE


# -- the keyboard and the answers ----------------------------------------------------------

def test_answers() -> None:
    terminal = Terminal().show("\033[c\033Z\033[5n\033[3;4H\033[6n")
    assert terminal.sent == b"\033[?1;2c" * 2 + b"\033[0n\033[3;4R"


def test_keys_in_their_modes() -> None:
    def press(modes: str, vt52: bool = False) -> bytes:
        terminal = Terminal(vt52).show(modes)
        terminal.arrow("up")
        for name in ("pf1", "7", "enter"):
            terminal.keypad(name)
        return terminal.sent

    assert press("") == b"\033[A\033OP7\r"
    assert press("\033[?1h\033=") == b"\033OA\033OP\033Ow\033OM"
    assert press("\033=\033>") == b"\033[A\033OP7\r"
    assert press("\033[?2l") == b"\033A\033P7\r"
    assert press("\033[?2l\033=") == press("\033=", vt52=True) == b"\033A\033P\033?w\033?M"


def test_vt52() -> None:
    terminal = Terminal().show("\033[?2l\033Y%*A\033AB\033D\033D\033DC\033HD\033Z")
    assert terminal.text()[:6] == ["D", "", "", "", "         C B", "          A"]
    assert terminal.sent == b"\033/Z"
    terminal.show("\033<\033[2;2HE")
    assert terminal.text()[1] == " E"


def test_vt52_erasing_and_scrolling() -> None:
    terminal = Terminal(vt52=True).show("AAAA\r\nBBBB\r\nCCCC\033Y!\"\033K")
    assert terminal.text()[:3] == ["AAAA", "BB", "CCCC"]
    terminal.show("\033J")
    assert terminal.text() == screen("AAAA", "BB")
    terminal.show("\033H\033I")
    assert terminal.text() == screen("", "AAAA", "BB")


def test_a_real_vt52_stays_one() -> None:
    terminal = Terminal(vt52=True).show("\033Z\033<\033[H" + "A" * 90)
    assert terminal.sent == b"\033/K"
    assert terminal.text()[0].endswith("A") and terminal.text()[1] == ""


def test_the_host_keys_of_the_keypad() -> None:
    control, mac_keypad = 4, 0x20
    assert keypad_key("F2", 0) == "pf2"
    assert keypad_key("KP_7", 0) == keypad_key("KP_Home", 0) == "7"
    assert keypad_key("KP_Enter", 0) == keypad_key("Return", control) == "enter"
    assert keypad_key("5", control) == "5"
    assert keypad_key("5", mac_keypad, mac=True) == "5"
    for symbol, state in (("5", 0), ("Return", 0), ("a", control), ("F5", 0), ("5", mac_keypad)):
        assert keypad_key(symbol, state, mac=False) is None
