# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
The Tektronix 4010: what it stores and sends (graphics/tek4010.py), its line to the
emulator (serial_line.Line), --console raw, and the demonstration disk.
"""

from __future__ import annotations

import shutil
import sys
import time
import xml.etree.ElementTree as ElementTree
from collections.abc import Callable
from pathlib import Path

import pytest

from pdp11.control.front_panel import ODT
from pdp11.graphics.tek4010 import (
    ALPHA,
    ERASE_TIME,
    GIN,
    GRAPH,
    HOME_Y,
    Character,
    Tek4010,
    Vector,
    glyph_runs,
    hard_copy,
)
from pdp11.graphics.terminal import RawTerminal
from pdp11.main import build_arg_parser, make_terminal
from pdp11.serial_line import Line
from pdp11.tests.test_console import FakeBackend, make_board

REPOSITORY = Path(__file__).parents[2]
DEMO = REPOSITORY / "demos" / "tek4010"
RAW = [sys.executable, "-m", "pdp11.main", "--console", "raw"]


@pytest.fixture
def sent() -> bytearray:
    return bytearray()


@pytest.fixture
def tube(sent: bytearray) -> Tek4010:
    return Tek4010(sent.extend)


def feed(tube: Tek4010, data: bytes) -> None:
    for byte in data:
        tube.feed(byte)


def address(x: int, y: int) -> bytes:
    return bytes([0o40 | y >> 5, 0o140 | y & 31, 0o40 | x >> 5, 0o100 | x & 31])


# -- alpha mode ----------------------------------------------------------------

def test_text_advances_and_lower_case_is_written_as_upper(tube: Tek4010) -> None:
    feed(tube, b"a B\r\n{")
    assert list(tube.stored) == [Character(0, HOME_Y, ord("A")), Character(28, HOME_Y, ord("B")),
                                 Character(0, HOME_Y - 22, ord("["))]


def test_characters_that_the_4010_does_not_write(tube: Tek4010) -> None:
    feed(tube, b"|}~\x7f\0")
    assert not tube.stored and tube.x == 0


def test_a_line_has_74_characters(tube: Tek4010) -> None:
    feed(tube, b"X" * 74)
    assert (tube.x, tube.y) == (0, HOME_Y - 22)


def test_second_column_and_full_page(tube: Tek4010) -> None:
    feed(tube, b"\r\n" * 34)
    assert (tube.y, tube.margin) == (19, 0)                 # the 35th line
    feed(tube, b"\r\n\r")
    assert (tube.x, tube.y, tube.margin, tube.page_full) == (512, HOME_Y, 1, False)
    feed(tube, b"\r\n" * 35)
    assert tube.page_full
    tube.page()
    assert (tube.x, tube.y, tube.margin, tube.page_full) == (0, HOME_Y, 0, False)


def test_erase_needs_escape_before_the_form_feed(tube: Tek4010) -> None:
    feed(tube, b"X\x0c")
    assert tube.stored
    tube.feed(0o33)
    assert tube.feed(0o14) == ERASE_TIME
    assert not tube.stored and (tube.x, tube.y) == (0, HOME_Y)


# -- graph mode ----------------------------------------------------------------

def test_the_square_with_diagonals_from_the_users_manual(tube: Tek4010) -> None:
    """Fig. 3-8: typed with the keys that the 4010 has, and leaving out what it may."""
    feed(tube, b"\x1d \x7f @" + b"7\x7f @" + b"7\x7f?_" + b" \x7f?_" + b" \x7f @" + b"7\x7f?_")
    assert list(tube.stored) == [
        Vector(0, 31, 0, 767), Vector(0, 767, 1023, 767), Vector(1023, 767, 1023, 31),
        Vector(1023, 31, 0, 31), Vector(0, 31, 1023, 767)]


def test_bytes_that_do_not_change_can_be_left_out(tube: Tek4010) -> None:
    feed(tube, b"\x1d" + address(100, 200))
    feed(tube, bytes([0o100 | 101 & 31]))                                    # low X
    feed(tube, bytes([0o140 | 201 & 31, 0o100 | 101 & 31]))                  # low Y
    feed(tube, bytes([0o140 | 201 & 31, 0o40 | 300 >> 5, 0o100 | 300 & 31])) # high X
    feed(tube, bytes([0o40 | 400 >> 5, 0o100 | 300 & 31]))                   # high Y
    high_y = 400 & ~31 | 201 & 31
    assert list(tube.stored) == [Vector(100, 200, 101, 200), Vector(101, 200, 101, 201),
                                 Vector(101, 201, 300, 201), Vector(300, 201, 300, high_y)]


def test_gs_moves_without_drawing_and_us_writes_where_the_beam_is(tube: Tek4010) -> None:
    feed(tube, b"\x1d" + address(10, 10) + b"\x1d" + address(500, 300) + b"\x1fA")
    assert list(tube.stored) == [Character(500, 300, ord("A"))]
    feed(tube, b"\x1d" + address(500, 300)[3:])             # the address is remembered
    assert (tube.x, tube.y) == (500, 300)


def test_cr_ends_graph_mode_at_the_margin(tube: Tek4010) -> None:
    feed(tube, b"\x1d" + address(500, 300) + b"\r")
    assert (tube.mode, tube.x, tube.y) == (ALPHA, 0, 300)


# -- reports to the computer ----------------------------------------------------

def test_a_key_sends_the_crosshair(tube: Tek4010, sent: bytearray) -> None:
    feed(tube, b"\x1b\x1a")
    assert tube.mode == GIN
    tube.move_crosshair(517, 2000)
    assert tube.cross_y == 779                              # the top of the screen
    tube.key(ord("K"))
    assert sent == bytes([ord("K"), 0o40 | 517 >> 5, 0o40 | 517 & 31, 0o40 | 779 >> 5,
                          0o40 | 779 & 31, 0o15])
    # The echo of that is not written, and its CR switches the characters on again.
    feed(tube, bytes(sent) + b"A")
    assert list(tube.stored) == [Character(0, HOME_Y, ord("A"))]


def test_enquiry(tube: Tek4010, sent: bytearray) -> None:
    feed(tube, b"\x1b\x05")
    assert sent == bytes([0o45, 0o40, 0o40, 0o40 | HOME_Y >> 5, 0o40 | HOME_Y & 31, 0o15])
    sent.clear()
    feed(tube, b"\x1d" + address(100, 200) + b"\x1b\x05")
    assert sent[0] == 0o51 and tube.mode == GRAPH
    sent.clear()
    tube.move_crosshair(3, 4)
    feed(tube, b"\x1b\x1a\x1b\x05")
    assert sent == b"\x20\x23\x20\x24\r" and tube.mode == ALPHA


# -- pictures --------------------------------------------------------------------

def test_font_has_a_shape_for_every_character() -> None:
    shapes = {tuple(glyph_runs(code)) for code in range(0o41, 0o140)}
    assert len(shapes) == 63 and () not in shapes
    assert glyph_runs(ord("L")) == [(0, 0, 4), *((row, 0, 0) for row in range(1, 7))]


def test_hard_copy_is_svg(tube: Tek4010) -> None:
    feed(tube, b"<\x1d" + address(0, 0) + address(1023, 779))
    picture = ElementTree.fromstring(hard_copy(list(tube.stored)))
    paths = picture.findall(".//{http://www.w3.org/2000/svg}path")
    assert paths[0].get("d") == "M0 780L1023 1" and paths[1].get("d")


# -- the line, and --console raw ---------------------------------------------------

def wait_for(condition: Callable[[], bool], seconds: float = 30.0) -> None:
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.005)


def test_the_line_passes_every_character_both_ways() -> None:
    data = bytes(range(128))
    echo = "import os\nn = 0\nwhile n < 128:\n b = os.read(0, 256); n += len(b); os.write(1, b)"
    line = Line([sys.executable, "-c", echo])
    received = bytearray()
    line.send(data)

    def finished() -> bool:
        received.extend(line.receive(50))
        return not line.open

    wait_for(finished)
    assert received == data
    line.close()
    assert line.wait() == 0


def test_console_raw_passes_nul_and_del() -> None:
    backend = FakeBackend()
    terminal = make_terminal("raw", backend)
    for byte in (0, 0o177, 0o35):
        terminal.write(byte)
    assert backend.output == [0, 0o177, 0o35]


def test_odt_echoes_on_a_raw_terminal() -> None:
    board, _ = make_board()
    backend = FakeBackend(b"2001\x7f/\rQ\r")
    assert ODT(board, RawTerminal(backend)).run() == "quit"
    assert backend.text() == "@2001\b/\r\n000200/ 000000\r\n@Q\r\n"


def test_break_and_hanging_up_stop_the_emulator(tmp_path: Path) -> None:
    line = Line([*RAW, "--machine", "11/20", "--save", str(tmp_path / "snapshot")])
    output = bytearray()

    def prompt() -> bool:
        output.extend(line.receive(1000))
        return output.endswith(b"@")

    wait_for(prompt)                         # it halts at 0
    time.sleep(0.3)
    assert line.receive(1000) == b""         # and waits there
    line.close()
    assert line.wait(20) == 0
    assert (tmp_path / "snapshot").exists()


def test_options() -> None:
    args = build_arg_parser().parse_args(["--machine", "11/03", "--console", "4010"])
    assert (args.console, args.baud, args.line2) == ("4010", None, None)


# -- the demonstration ---------------------------------------------------------------

@pytest.mark.slow
def test_demonstration_on_an_1103(tmp_path: Path) -> None:
    for name, image in (("system", REPOSITORY / "images" / "RTV4RK.00"),
                        ("demo", DEMO / "tekdem.rx01")):
        shutil.copyfile(image, tmp_path / name)
    line = Line([*RAW, "--machine", "11/03", "--rk", str(tmp_path / "system"),
                 "--disk", str(tmp_path / "demo"), "--boot", "rk"])
    tube = Tek4010(line.send)
    written = bytearray()

    def run_until(condition: Callable[[], bool]) -> None:
        def ready() -> bool:
            data = line.receive(4096)
            feed(tube, data)
            written.extend(data.replace(b"\0", b""))
            assert line.open
            return condition()
        wait_for(ready, 60)

    def type_in(text: str) -> None:
        written.clear()
        for character in text:
            tube.key(ord(character))

    try:
        run_until(lambda: written.endswith(b"D 56=0\r\n\r\n."))
        type_in("RUN DX0:TEKDEM\r")
        run_until(lambda: written.endswith(b"WHICH? "))
        type_in("1")
        run_until(lambda: written.endswith(b"MENU"))
        vectors = [mark for mark in tube.stored if isinstance(mark, Vector)]
        assert vectors[0] == Vector(100, 700, 100, 80)       # the axes
        assert vectors[1] == Vector(100, 390, 980, 390)
        solid = {(v.x0, v.x1) for v in vectors}              # the wave has no gaps
        assert all((x, x + 4) in solid for x in range(100, 980, 4))
        assert max(v.y0 for v in vectors[21:]) == 660
        assert 120 <= min(v.y1 for v in vectors[21:]) < 135

        type_in(" 4")                                        # the crosshair
        points = [(200, 200), (400, 500), (1023, 31)]
        for x, y in points:
            run_until(lambda: tube.mode == GIN)
            tube.move_crosshair(x, y)
            tube.key(ord(" "))
        run_until(lambda: tube.mode == GIN)
        assert [mark for mark in tube.stored if isinstance(mark, Vector)] == [
            Vector(200, 200, 200, 200), Vector(200, 200, 400, 500), Vector(400, 500, 1023, 31)]
    finally:
        line.close()


def test_demonstration_disk_holds_the_source() -> None:
    """RX01 sectors are interleaved, so look at the parts that lie together."""
    disk = (DEMO / "tekdem.rx01").read_bytes()
    source = (DEMO / "TEKDEM.MAC").read_bytes().replace(b"\n", b"\r\n")
    missing = [i for i in range(0, len(source) - 127, 128) if source[i:i + 128] not in disk]
    assert not missing
