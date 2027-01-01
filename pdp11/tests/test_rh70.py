# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
The RH70 Massbus controller and its RP06/RP07 drives (spec §7/§16): registers,
data transfers with implied seeks, overlapped seeks, interrupts and errors.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pdp11.board import SystemBoard
from pdp11.bus.massbus import (
    BR_LEVEL,
    CS1_DONE,
    CS1_DVA,
    CS1_FNC_SHIFT,
    CS1_GO,
    CS1_IE,
    CS1_SC,
    CS1_TRE,
    CS1_UAE_MASK,
    CS1_UAE_SHIFT,
    CS2_CLR,
    CS2_ERR,
    CS2_NED,
    CS2_NEM,
    CS2_PGE,
    CS2_WCE,
    DS_ATA,
    DS_DPR,
    DS_DRY,
    DS_ERR,
    DS_LST,
    DS_MOL,
    DS_PIP,
    DS_VV,
    ER1_AOE,
    ER1_IAE,
    ER1_ILF,
    ER1_RMR,
    ER1_UNS,
    FNC_DRIVE_CLEAR,
    FNC_PACK_ACK,
    FNC_READ,
    FNC_SEEK,
    FNC_WRITE,
    FNC_WRITE_CHECK,
    RH70_BASE,
    RHBA,
    RHBAE,
    RHCS1,
    RHCS2,
    RHWC,
    RPAS,
    RPCC,
    RPDA,
    RPDC,
    RPDS,
    RPDT,
    RPER1,
    SEARCH_CYCLES,
    VECTOR_RP,
)
from pdp11.config.profiles import PROFILES
from pdp11.devices.rh70_rp import RH70, TYPE_CODES, RPDrive
from pdp11.disk_images.container import (
    RP_GEOMETRY,
    RP_SECTOR,
    RawDiskImage,
    open_disk_image,
    open_rp,
)
from pdp11.system_clock import SystemClock

RP06_SECTORS = RP_GEOMETRY["RP06"].sector_count
CYLINDER = 19 * 22              # sectors in an RP06 cylinder


class Rig:
    """An 11/70 with an RH70 and two RP06 drives."""

    def __init__(self, tmp_path: Path) -> None:
        self.clock = SystemClock()
        self.board = SystemBoard(PROFILES["11/70"], self.clock)
        self.images = [RawDiskImage(str(tmp_path / f"db{n}.dsk"), RP_SECTOR, RP06_SECTORS)
                       for n in range(2)]
        self.rh = RH70(self.clock, self.board.massbus_host, *map(RPDrive, self.images))
        self.board.attach_device(RH70_BASE, self.rh)

    def read(self, reg: int) -> int:
        return self.board.read_word(RH70_BASE + reg)

    def write(self, reg: int, value: int) -> None:
        self.board.write_word(RH70_BASE + reg, value)

    def command(self, function: int, flags: int = CS1_IE) -> None:
        self.write(RHCS1, flags | function << CS1_FNC_SHIFT | CS1_GO)

    def run(self, cycles: int = 2_000_000) -> int:
        """Let time pass; return the number of words transferred."""
        for event in self.clock.advance(cycles):
            event()
        words = 0
        while self.rh.dma_request():
            self.board.service_dma()
            words += 1
        return words

    def transfer(self, function: int, words: int, block: int, addr: int = 0o2000) -> int:
        self.write(RHWC, -words & 0o177777)
        self.write(RHBA, addr & 0o177777)
        self.write(RHBAE, addr >> 16)
        self.write(RPDC, block // CYLINDER)
        self.write(RPDA, block % CYLINDER // 22 << 8 | block % 22)
        self.command(function, CS1_IE | addr >> 16 << CS1_UAE_SHIFT & CS1_UAE_MASK)
        return self.run()


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


def fill(image: RawDiskImage, block: int, word: int) -> None:
    image.write_sector(block, word.to_bytes(2, "little") * 256)


def test_registers_after_reset(rig: Rig) -> None:
    assert rig.read(RHCS1) == CS1_DVA | CS1_DONE
    assert rig.read(RPDS) == DS_DPR | DS_MOL | DS_DRY
    rig.command(FNC_PACK_ACK, 0)
    assert rig.read(RPDS) & DS_VV
    assert rig.read(RPDT) == 0o020022
    assert rig.rh.interrupt_pending() is None


def test_read_needs_no_seek_and_crosses_a_cylinder(rig: Rig) -> None:
    """The heads move by themselves, and the transfer carries on past the last
    sector of the cylinder."""
    first = 100 * CYLINDER - 1
    fill(rig.images[0], first, 0o111)
    fill(rig.images[0], first + 1, 0o222)
    assert rig.transfer(FNC_READ, 512, first) == 512
    ram = rig.board.ram
    assert [ram.read_word(a) for a in (0o2000, 0o2776, 0o3000, 0o3776)] == [0o111] * 2 + [0o222] * 2
    assert (rig.read(RPDC), rig.read(RPCC), rig.read(RPDA)) == (100, 100, 1)
    assert (rig.read(RHWC), rig.read(RHBA)) == (0, 0o4000)
    assert rig.read(RHCS1) & (CS1_DONE | CS1_IE | CS1_SC) == CS1_DONE | CS1_IE
    assert rig.rh.interrupt_pending() == (VECTOR_RP, BR_LEVEL)
    rig.rh.interrupt_acknowledged(VECTOR_RP)
    assert rig.rh.interrupt_pending() is None and not rig.read(RHCS1) & CS1_IE


def test_write_fills_the_last_sector_with_zeros(rig: Rig) -> None:
    fill(rig.images[0], 5, 0o777)
    rig.board.ram.write_word(0o200000, 0o1234)          # needs the address extension
    assert rig.transfer(FNC_WRITE, 1, 5, addr=0o200000) == 1
    assert rig.images[0].read_sector(5) == bytes((0o234, 0o2)) + bytes(510)


def test_write_check(rig: Rig) -> None:
    fill(rig.images[0], 3, 0)
    assert rig.transfer(FNC_WRITE_CHECK, 256, 3) == 256
    assert not rig.read(RHCS2) & CS2_WCE
    rig.board.ram.write_word(0o2010, 1)
    assert rig.transfer(FNC_WRITE_CHECK, 256, 3) == 5
    assert rig.read(RHCS2) & CS2_WCE and rig.read(RHCS1) & CS1_TRE


def test_overlapped_seeks(rig: Rig) -> None:
    for unit, cylinder in ((0, 200), (1, 5)):
        rig.write(RHCS2, unit)
        rig.write(RPDC, cylinder)
        rig.command(FNC_SEEK)
        assert rig.read(RPDS) & (DS_PIP | DS_DRY) == DS_PIP
    assert rig.read(RHCS1) & CS1_DONE                   # the controller itself is free
    assert rig.rh.interrupt_pending() is None
    rig.run(RPDrive().seek_delay(5) + SEARCH_CYCLES)
    assert rig.read(RPAS) == 0b10                       # drive 1 is there first
    assert rig.rh.interrupt_pending() == (VECTOR_RP, BR_LEVEL)
    rig.run()
    assert rig.read(RPAS) == 0b11
    assert rig.read(RPCC) == 5 and rig.read(RPDS) & (DS_ATA | DS_DRY) == DS_ATA | DS_DRY
    rig.write(RPAS, 0b11)
    assert rig.read(RPAS) == 0 and not rig.read(RHCS1) & CS1_SC


def test_seek_to_the_same_cylinder_ends_at_once(rig: Rig) -> None:
    """RSX-11D writes RHCS1 again within 0.3 ms of such a seek."""
    rig.command(FNC_SEEK)
    rig.run(200)
    assert rig.read(RPDS) & (DS_ATA | DS_DRY) == DS_ATA | DS_DRY


def test_all_eight_drives_exist(rig: Rig) -> None:
    """RSX-11D looks for each drive when it starts. A nonexistent drive error
    would make it lose its first requests."""
    for unit in range(7, -1, -1):
        rig.write(RHCS2, unit)
        assert rig.read(RPDS) & DS_DPR
        assert bool(rig.read(RPDS) & DS_MOL) == (unit < 2)
    assert not rig.read(RHCS2) & CS2_NED


def test_controller_clear(rig: Rig) -> None:
    rig.write(RHWC, 0o177400)
    rig.command(FNC_READ)
    rig.command(FNC_READ)
    assert rig.read(RHCS2) & CS2_PGE
    assert rig.read(RHCS1) & (CS1_TRE | CS1_SC) == CS1_TRE | CS1_SC
    rig.write(RHCS2, CS2_CLR)
    assert not rig.read(RHCS2) & CS2_ERR
    assert rig.read(RHCS1) == CS1_DVA | CS1_DONE


def test_second_transfer_while_busy_is_a_program_error(rig: Rig) -> None:
    rig.write(RHWC, 0o177400)
    rig.command(FNC_READ)
    assert not rig.read(RHCS1) & CS1_DONE
    rig.command(FNC_READ)
    assert rig.read(RHCS2) & CS2_PGE


def test_drive_errors(rig: Rig) -> None:
    rig.write(RPDC, 815)                                # there are 815 cylinders, 0-814
    rig.command(FNC_SEEK)
    assert rig.read(RPER1) == ER1_IAE
    assert rig.read(RPDS) & (DS_ATA | DS_ERR) == DS_ATA | DS_ERR
    rig.command(FNC_SEEK)                               # refused until the error is cleared
    assert rig.read(RPER1) == ER1_IAE | ER1_ILF
    rig.command(FNC_DRIVE_CLEAR)
    assert rig.read(RPER1) == 0 and rig.read(RPAS) == 0
    rig.write(RPDC, 10)
    rig.command(FNC_SEEK)
    rig.write(RPDC, 20)                                 # the drive is busy
    assert rig.read(RPER1) == ER1_RMR and rig.read(RPDC) == 10


def test_transfer_past_the_end_of_the_pack(rig: Rig) -> None:
    assert rig.transfer(FNC_READ, 512, RP06_SECTORS - 1) == 256
    assert rig.read(RPER1) == ER1_AOE and rig.read(RPDS) & DS_LST
    assert rig.read(RHCS1) & (CS1_DONE | CS1_TRE) == CS1_DONE | CS1_TRE


def test_nonexistent_memory(rig: Rig) -> None:
    rig.transfer(FNC_READ, 256, 0, addr=0o17757776)
    assert rig.read(RHCS2) & CS2_NEM and rig.read(RHCS1) & CS1_TRE


def test_drive_without_a_pack() -> None:
    clock = SystemClock()
    board = SystemBoard(PROFILES["11/70"], clock)
    board.attach_device(RH70_BASE, RH70(clock, board.massbus_host, RPDrive()))
    assert board.read_word(RH70_BASE + RPDS) == DS_DPR
    board.write_word(RH70_BASE + RHCS1, FNC_READ << CS1_FNC_SHIFT | CS1_GO)
    assert board.read_word(RH70_BASE + RPER1) == ER1_UNS


def test_byte_access(rig: Rig) -> None:
    rig.write(RHWC, 0o123456)
    rig.board.write_byte(RH70_BASE + RHWC, 0)
    assert rig.read(RHWC) == 0o123400
    assert rig.board.read_byte(RH70_BASE + RHWC + 1) == 0o247
    rig.board.write_byte(RH70_BASE + RHCS1 + 1, 0o3)    # address extension only
    assert rig.read(RHBAE) == 3 and rig.read(RHCS1) & CS1_DONE


def test_snapshot(rig: Rig, tmp_path: Path) -> None:
    rig.write(RHWC, 0o177400)
    rig.write(RPDA, 3)
    rig.command(FNC_READ)
    state = rig.rh.serialize()
    other = RH70(SystemClock(), rig.board.massbus_host, RPDrive(), RPDrive())
    other.deserialize(state)
    assert other.serialize() | {"drives": None} == state | {"drives": None}
    assert (other.wc, other.drives[0].da, other.done) == (0o177400, 3, False)
    del state["drives"]
    with pytest.raises(ValueError, match="drives"):
        other.deserialize(state)


@pytest.mark.parametrize("kind", RP_GEOMETRY)
def test_image_size_picks_the_drive(tmp_path: Path, kind: str) -> None:
    path = tmp_path / kind
    with open(path, "wb") as f:
        f.truncate(RP_SECTOR * RP_GEOMETRY[kind].sector_count)
    drive = RPDrive(open_disk_image(str(path)))
    assert drive.kind == kind and drive.read_register(RPDT, 0) == TYPE_CODES[kind]


def test_new_and_short_images_become_an_rp06_with_a_bad_sector_file(tmp_path: Path) -> None:
    short = tmp_path / "short.dsk"
    short.write_bytes(b"x" * 1024)
    for image in (open_rp(str(short)), open_rp(str(tmp_path / "new.dsk"))):
        assert RPDrive(image).kind == "RP06"
        table = image.read_sector(RP06_SECTORS - 22)
        assert table == bytes.fromhex("e514e51400000000") + b"\xff" * 504
