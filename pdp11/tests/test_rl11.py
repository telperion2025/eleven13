# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
RL11/RL01 tests (devices/rl11.py; SIMH pdp11_rl.c): register file, GSTA,
relative SEEK, WRITE/READ sector round-trip via NPR word stealing, WCHK
mismatch -> CRC, vector 000160 at BR5, snapshot round-trip.
"""

from __future__ import annotations

import pytest

from pdp11.board import SystemBoard
from pdp11.config.profiles import PROFILES
from pdp11.devices.rl11 import (
    FNC_GSTA,
    FNC_READ,
    FNC_SEEK,
    FNC_WCHK,
    FNC_WRITE,
    RL11,
    RL11_BASE,
    RLBA,
    RLCS,
    RLCS_CRC,
    RLCS_DONE,
    RLCS_DRDY,
    RLCS_HNF,
    RLCS_IE,
    RLDA,
    RLDA_GS,
    RLDA_SK_DIR,
    RLDS_BHO,
    RLDS_HDO,
    RLDS_LOCK,
    RLMP,
    SEEK_PER_CYL_CYCLES,
    RLDrive,
)
from pdp11.disk_images.container import open_rl
from pdp11.system_clock import SystemClock


def make(tmp_path, image=None) -> tuple[RL11, SystemBoard, SystemClock]:
    clock = SystemClock()
    board = SystemBoard(PROFILES["11/20"], clock)
    if image is None:
        image = open_rl(str(tmp_path / "test.rl01"))
    dev = RL11(clock, board.dma_host)
    dev.drive.image = image
    board.attach_device(RL11_BASE, dev)
    return dev, board, clock


def drain(clock: SystemClock, cycles: int) -> None:
    for fn in clock.advance(cycles):
        fn()


def run_dma(board: SystemBoard, dev: RL11, limit: int = 100000) -> int:
    n = 0
    while dev.dma_request() and n < limit:
        board.service_dma()
        n += 1
    return n


def _go(dev: RL11, fct: int) -> None:
    """RLCS write with DONE clear starts a command (no GO bit, SIMH rl_wr)."""
    dev.write_word(RLCS, (fct << 1) | RLCS_IE)


def test_rl11_reset_and_drdy(tmp_path):
    dev, _b, _c = make(tmp_path)
    assert dev.read_word(RLCS) & RLCS_DONE
    assert dev.read_word(RLCS) & RLCS_DRDY           # pack loaded, ready
    assert dev.interrupt_pending() is None


def test_rl11_get_status(tmp_path):
    dev, _b, _c = make(tmp_path)
    dev.write_word(RLDA, RLDA_GS)
    _go(dev, FNC_GSTA)
    assert dev.read_word(RLCS) & RLCS_DONE
    assert dev.read_word(RLMP) & (RLDS_LOCK | RLDS_BHO | RLDS_HDO)


def test_rl11_seek_relative(tmp_path):
    dev, _b, clock = make(tmp_path)
    dev.write_word(RLDA, (10 << 7) | RLDA_SK_DIR)     # +10 cylinders outward
    _go(dev, FNC_SEEK)
    assert dev.read_word(RLCS) & RLCS_DONE == 0        # seek pending
    drain(clock, 10 * SEEK_PER_CYL_CYCLES + 1)
    assert dev.read_word(RLCS) & RLCS_DONE
    assert dev.drive.cylinder == 10
    assert dev.interrupt_pending() == (0o160, 5)


def test_rl11_write_then_read_sector(tmp_path):
    dev, board, clock = make(tmp_path)
    for i in range(128):
        board.ram.write_word(0o1000 + 2 * i, 0o100000 + i)
    dev.write_word(RLBA, 0o1000)
    dev.write_word(RLDA, 0)                              # cyl 0 head 0 sect 0
    dev.write_word(RLMP, (-128) & 0o177777)              # 128 words = 1 sector
    _go(dev, FNC_WRITE)
    n = run_dma(board, dev)
    assert n == 128
    assert dev.read_word(RLCS) & RLCS_DONE
    assert dev.drive.sectors_written == 1
    # read it back into a different buffer
    dev.write_word(RLBA, 0o2000)
    dev.write_word(RLDA, 0)
    dev.write_word(RLMP, (-128) & 0o177777)
    _go(dev, FNC_READ)
    run_dma(board, dev)
    for i in range(128):
        assert board.ram.read_word(0o2000 + 2 * i) == 0o100000 + i
    assert dev.interrupt_pending() == (0o160, 5)


def test_rl11_write_check_mismatch_sets_crc(tmp_path):
    dev, board, clock = make(tmp_path)
    dev.write_word(RLBA, 0o1000)
    dev.write_word(RLDA, 0)
    dev.write_word(RLMP, (-4) & 0o177777)
    _go(dev, FNC_WRITE)
    run_dma(board, dev)
    board.ram.write_word(0o1000, 0o123456)               # corrupt memory
    dev.write_word(RLBA, 0o1000)
    dev.write_word(RLDA, 0)
    dev.write_word(RLMP, (-4) & 0o177777)
    _go(dev, FNC_WCHK)
    run_dma(board, dev)
    assert dev.read_word(RLCS) & RLCS_CRC


def test_rl11_snapshot_roundtrip(tmp_path):
    dev, board, clock = make(tmp_path)
    dev.write_word(RLBA, 0o1000)
    dev.write_word(RLDA, (3 << 7))
    dev.write_word(RLMP, (-128) & 0o177777)
    _go(dev, FNC_WRITE)
    run_dma(board, dev)
    state = dev.serialize()
    dev2, board2, _c2 = make(tmp_path)
    dev2.deserialize(state)
    assert dev2.rlcs == dev.rlcs and dev2.rlda == dev.rlda
    with pytest.raises(ValueError):
        dev2.deserialize({"base": 0})


def test_rl11_two_drives(tmp_path):
    clock = SystemClock()
    board = SystemBoard(PROFILES["11/20"], clock)
    packs = [open_rl(str(tmp_path / name)) for name in ("a.rl02", "b.rl02")]
    packs[1].write_sector(0, b"\x34\x12" * 128)
    dev = RL11(clock, board.dma_host, *(RLDrive(pack) for pack in packs))
    board.attach_device(RL11_BASE, dev)
    dev.write_word(RLBA, 0o1000)
    dev.write_word(RLDA, 0)
    dev.write_word(RLMP, -128 & 0o177777)
    dev.write_word(RLCS, 1 << 8 | FNC_READ << 1)
    run_dma(board, dev)
    assert board.ram.read_word(0o1000) == 0x1234
    assert [drive.sectors_read for drive in dev.drives] == [0, 1, 0, 0]


def test_new_rl_pack_has_an_empty_bad_sector_list(tmp_path):
    """An all-zero list would mean that dozens of sectors are bad."""
    pack = open_rl(str(tmp_path / "new.rl02"))
    first = pack.sector_count - 40                       # the last track
    assert pack.read_sector(first)[:8] == b"\xe5\x14\xe5\x14\0\0\0\0"
    assert set(pack.read_sector(first)[8:]) == {0xFF}


def test_used_rl_pack_keeps_its_last_track(tmp_path):
    path = str(tmp_path / "used.rl02")
    pack = open_rl(path)
    pack.write_sector(pack.sector_count - 40, b"\x55" * 256)
    pack.flush()
    assert open_rl(path).read_sector(pack.sector_count - 40) == b"\x55" * 256


def test_registers_written_during_a_transfer(tmp_path):
    """Another drive, without a pack, is selected, and then an address past the end of the track."""
    dev, board, _clock = make(tmp_path)
    for register, value in ((RLCS, 0o400 | RLCS_DONE), (RLDA, 0o50)):
        for function in (FNC_WRITE, FNC_READ):
            dev.write_word(RLCS, RLCS_DONE)
            dev.write_word(RLDA, 0)
            dev.write_word(RLMP, (0o200000 - 200) & 0o177777)      # two sectors
            _go(dev, function)
            board.service_dma()
            dev.write_word(register, value)
            assert run_dma(board, dev) == (199 if register == RLCS else 127)
            assert bool(dev.read_word(RLCS) & RLCS_HNF) == (register == RLDA)
