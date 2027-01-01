# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
The TU45 tapes on the 11/70's Massbus (devices/rh70_tu.py): spacing, reading,
writing, rewinding, errors, interrupts and snapshots.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pdp11.board import SystemBoard
from pdp11.bus.massbus import (
    BR_LEVEL,
    CS1_DONE,
    CS1_FNC_SHIFT,
    CS1_GO,
    CS1_IE,
    CS1_TRE,
    CS2_NED,
    CS2_WCE,
    DS_ATA,
    DS_ERR,
    DS_MOL,
    DS_PIP,
    DT_TAPE_NONE,
    DT_TAPE_TU45,
    FNC_CHECK_FORWARD,
    FNC_DRIVE_CLEAR,
    FNC_READ_FORWARD,
    FNC_READ_REVERSE,
    FNC_REWIND,
    FNC_SPACE_FORWARD,
    FNC_SPACE_REVERSE,
    FNC_UNLOAD,
    FNC_WRITE,
    FNC_WRITE_MARK,
    FS_BOT,
    FS_RDY,
    FS_SSC,
    FS_TMK,
    FS_WRL,
    RHBA,
    RHCS1,
    RHCS2,
    RHWC,
    RPAS,
    TC_CORE_DUMP,
    TC_FCS,
    TC_FORMAT_SHIFT,
    TC_PRESET,
    TU_BASE,
    TUDT,
    TUER,
    TUER_FCE,
    TUER_FER,
    TUER_ILF,
    TUER_NXF,
    TUER_OPI,
    TUER_RMR,
    TUER_UNS,
    TUFC,
    TUFS,
    TUTC,
    VECTOR_TU,
)
from pdp11.config.profiles import PROFILES
from pdp11.devices.rh70_tu import TU45
from pdp11.devices.tm11 import REWIND_CYCLES
from pdp11.disk_images.container import TapImage
from pdp11.system_clock import SystemClock

BUFFER = 0o1000


class Rig:
    """An 11/70 with TU45 drives."""

    def __init__(self, *tapes: TapImage) -> None:
        self.clock = SystemClock()
        self.board = SystemBoard(PROFILES["11/70"], self.clock)
        self.tu = TU45(self.clock, self.board.massbus_host, *tapes)
        self.board.attach_device(TU_BASE, self.tu)
        self.write(TUTC, TC_PRESET)

    def read(self, reg: int) -> int:
        return self.tu.read_word(reg)

    def write(self, reg: int, value: int) -> None:
        self.tu.write_word(reg, value & 0o177777)

    def command(self, function: int) -> None:
        self.write(RHCS1, CS1_IE | function << CS1_FNC_SHIFT | CS1_GO)

    def run(self, cycles: int = 20_000) -> None:
        for _ in range(cycles // 100):
            for event in self.clock.advance(100):
                event()
            while self.tu.dma_request():
                self.board.service_dma()

    def transfer(self, function: int, words: int, frames: int | None = None) -> None:
        self.write(RHWC, -words)
        self.write(RHBA, BUFFER)
        if frames is not None:
            self.write(TUFC, -frames)
        self.command(function)
        self.run()
        assert self.read(RHCS1) & CS1_DONE

    def memory(self, count: int) -> bytes:
        return bytes(self.board.ram.read_byte(BUFFER + i) for i in range(count))

    def store(self, data: bytes) -> None:
        for i, byte in enumerate(data):
            self.board.ram.write_byte(BUFFER + i, byte)


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(TapImage(str(tmp_path / "t.tap"), [b"ABCD", b"efgh", None, b"last"]))


def test_status_of_a_loaded_drive(rig: Rig) -> None:
    assert rig.read(TUFS) & (DS_MOL | FS_BOT | FS_RDY | FS_WRL) == DS_MOL | FS_BOT | FS_RDY
    assert rig.read(TUDT) == DT_TAPE_TU45
    rig.write(TUTC, TC_PRESET | 1)
    assert rig.read(TUDT) == DT_TAPE_NONE and not rig.read(TUFS) & DS_MOL


def test_read(rig: Rig) -> None:
    rig.transfer(FNC_READ_FORWARD, 2)
    assert rig.memory(4) == b"ABCD"
    assert rig.read(TUFC) == 4 and rig.read(RHWC) == 0 and rig.read(TUER) == 0
    assert rig.tu.interrupt_pending() == (VECTOR_TU, BR_LEVEL)
    assert not rig.read(TUFS) & DS_ATA              # a transfer ends without attention


def test_short_record_sets_frame_count_error(rig: Rig) -> None:
    rig.transfer(FNC_READ_FORWARD, 10)
    assert rig.memory(4) == b"ABCD"
    assert rig.read(TUER) == TUER_FCE and rig.read(RHWC) == -8 & 0o177777
    assert rig.read(TUFS) & (DS_ATA | DS_ERR) == DS_ATA | DS_ERR


def test_long_record_is_cut_off(rig: Rig) -> None:
    rig.transfer(FNC_READ_FORWARD, 1)
    assert rig.memory(4) == b"AB\0\0" and rig.read(TUFC) == 4
    rig.transfer(FNC_READ_FORWARD, 2)
    assert rig.memory(4) == b"efgh"


def test_space_and_tape_mark(rig: Rig) -> None:
    rig.write(TUFC, -5)
    rig.command(FNC_SPACE_FORWARD)
    assert rig.read(TUFS) & (DS_PIP | FS_RDY) == DS_PIP
    rig.run()
    assert rig.read(TUFS) & (FS_TMK | DS_ATA) == FS_TMK | DS_ATA
    assert rig.read(TUFC) == -2 & 0o177777 and rig.read(TUER) == TUER_FCE
    assert rig.tu.tape is not None and rig.tu.tape.pos == 3
    rig.command(FNC_DRIVE_CLEAR)
    rig.write(TUFC, -1)
    rig.command(FNC_SPACE_REVERSE)
    rig.run()
    assert rig.tu.tape.pos == 2 and rig.read(TUER) == 0


def test_read_reverse(rig: Rig) -> None:
    rig.transfer(FNC_READ_FORWARD, 2)
    rig.transfer(FNC_READ_REVERSE, 2)
    assert rig.memory(4) == b"DCBA" and rig.read(TUFS) & FS_BOT
    rig.command(FNC_READ_REVERSE)
    assert rig.read(TUER) == TUER_NXF


def test_end_of_tape_is_operation_incomplete(rig: Rig) -> None:
    assert rig.tu.tape is not None
    rig.tu.tape.pos = 4
    rig.transfer(FNC_READ_FORWARD, 2)
    assert rig.read(TUER) == TUER_OPI and rig.read(RHCS1) & CS1_TRE


@pytest.mark.parametrize(("frames", "record"), [(6, b"012345"), (5, b"01234")])
def test_write(rig: Rig, frames: int, record: bytes) -> None:
    rig.store(b"012345")
    rig.transfer(FNC_WRITE, 3, frames)
    assert rig.tu.tape is not None and rig.tu.tape.records == [record]
    assert rig.read(TUFC) == 0 and not rig.read(TUTC) & TC_FCS
    rig.command(FNC_WRITE)                          # no new frame count
    assert rig.read(TUER) == TUER_NXF


def test_core_dump_format(rig: Rig) -> None:
    """Each frame holds 4 bits."""
    rig.write(TUTC, TC_CORE_DUMP << TC_FORMAT_SHIFT)
    rig.store(b"\x21\x43")
    rig.transfer(FNC_WRITE, 1, 4)
    assert rig.tu.tape is not None and rig.tu.tape.records == [b"\1\2\3\4"]
    rig.tu.tape.rewind()
    rig.store(b"\0\0")
    rig.transfer(FNC_READ_FORWARD, 1)
    assert rig.memory(2) == b"\x21\x43"


def test_write_check(rig: Rig) -> None:
    rig.store(b"ABCDefgX")
    rig.transfer(FNC_CHECK_FORWARD, 2)
    assert not rig.read(RHCS2) & CS2_WCE
    rig.write(RHWC, -2)
    rig.write(RHBA, BUFFER + 4)
    rig.command(FNC_CHECK_FORWARD)
    rig.run()
    assert rig.read(RHCS2) & CS2_WCE and rig.read(RHCS1) & CS1_TRE


def test_write_mark(rig: Rig) -> None:
    rig.command(FNC_WRITE_MARK)
    rig.run()
    assert rig.tu.tape is not None and rig.tu.tape.records == [None]


def test_rewind_leaves_the_formatter_free(tmp_path: Path) -> None:
    rig = Rig(*(TapImage(str(tmp_path / f"{n}.tap"), [b"AB", b"CD"]) for n in range(2)))
    rig.transfer(FNC_READ_FORWARD, 1)
    rig.command(FNC_REWIND)
    assert rig.read(TUFS) & (DS_PIP | FS_RDY) == DS_PIP
    rig.write(TUTC, TC_PRESET | 1)
    rig.transfer(FNC_READ_FORWARD, 1)
    assert rig.read(TUER) == 0
    rig.write(TUTC, TC_PRESET)
    rig.command(FNC_READ_FORWARD)                   # drive 0 is still rewinding
    assert rig.read(TUER) == TUER_ILF
    rig.command(FNC_DRIVE_CLEAR)
    rig.command(FNC_REWIND)
    rig.run(REWIND_CYCLES + 200)
    assert rig.read(TUFS) & (FS_BOT | FS_SSC | DS_ATA) == FS_BOT | FS_SSC | DS_ATA
    rig.write(RPAS, 1)
    assert rig.read(RPAS) == 0


def test_there_is_one_formatter(rig: Rig) -> None:
    rig.write(RHCS2, 1)
    assert rig.read(TUFS) == 0
    assert rig.read(RHCS2) & CS2_NED and rig.read(RHCS1) & CS1_TRE


def test_unload(rig: Rig) -> None:
    rig.command(FNC_UNLOAD)
    rig.run(REWIND_CYCLES + 200)
    assert not rig.read(TUFS) & DS_MOL
    rig.command(FNC_READ_FORWARD)
    assert rig.read(TUER) == TUER_UNS


def test_bad_format_function_and_busy_register(rig: Rig) -> None:
    rig.write(TUTC, 0)
    rig.command(FNC_READ_FORWARD)
    assert rig.read(TUER) == TUER_FER
    rig.command(FNC_DRIVE_CLEAR)
    rig.command(0o02)
    assert rig.read(TUER) == TUER_ILF
    rig.command(FNC_DRIVE_CLEAR)
    rig.write(TUTC, TC_PRESET)
    rig.command(FNC_READ_FORWARD)
    rig.write(TUFC, 1)
    assert rig.read(TUER) & TUER_RMR


def test_write_locked_tape(tmp_path: Path) -> None:
    path = tmp_path / "x.tpc"
    path.write_bytes(b"\2\0AB")
    rig = Rig(TapImage(str(path)))
    assert rig.read(TUFS) & FS_WRL
    rig.command(FNC_WRITE_MARK)
    assert rig.read(TUER) == TUER_NXF


def test_snapshot_in_the_middle_of_a_read(rig: Rig) -> None:
    rig.write(RHWC, -2)
    rig.write(RHBA, BUFFER)
    rig.command(FNC_READ_FORWARD)
    while not rig.tu.dma_request():
        for event in rig.clock.advance(100):
            event()
    rig.board.service_dma()
    state = rig.tu.serialize()
    rig.board.service_dma()
    assert rig.memory(4) == b"ABCD"
    rig.store(b"\0\0\0\0")
    rig.tu.deserialize(state)
    rig.board.service_dma()
    assert rig.memory(4) == b"\0\0CD" and rig.read(RHCS1) & CS1_DONE
    del state["flags"]
    with pytest.raises(ValueError, match="flags"):
        rig.tu.deserialize(state)
