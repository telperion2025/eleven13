# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
M6: the 11/94 Q22-CD 22-bit Q-Bus map (spec §5.7/§6) — 16 entries of 256 KB
blocks at the 0o170400 window, always in use for Q-Bus DMA (dma_host), unlike
the 11/70 Unibus map which is MMR3-BME-gated. Plus the DCJ11_STRICT bus-error
model (§5.5).
"""

from __future__ import annotations

import pytest

from pdp11.bus.abstract_bus import BusInit
from pdp11.cpu.mmu import MMR0_MME, MMR3_KDS
from pdp11.memory.map_registers import Q22_MAP_WINDOW_BASE, Q22Map
from pdp11.tests.cpu_golden import make_machine


def test_q22map_translate_blocks():
    m = Q22Map()
    m.entries[0] = 0o040000
    assert m.translate(0o000123) == 0o040123
    m.entries[1] = 0o200000
    assert m.translate(0o1000000 + 0o777) == 0o200777       # block 1 (qa 0o1000000+, qa<21:18>)
    assert m.translate(0) == 0o040000                      # entry 0 covers block 0
    m.entries[0] = 0o17777600
    assert m.translate(0o177) == 0o17777777                # wraps at 22 bits


def test_q22map_window_read_write():
    _cpu, board = make_machine("11/94")
    assert isinstance(board.map, Q22Map)
    board.write_word(Q22_MAP_WINDOW_BASE + 0, 0o170000)     # entry 0 low word
    board.write_word(Q22_MAP_WINDOW_BASE + 2, 0o5)          # entry 0 bits <21:16>
    assert board.map.entries[0] == 0o1370000
    assert board.read_word(Q22_MAP_WINDOW_BASE + 0) == 0o170000
    assert board.read_word(Q22_MAP_WINDOW_BASE + 2) == 0o5
    board.write_word(Q22_MAP_WINDOW_BASE + 4, 0o000777)     # entry 1
    assert board.map.entries[1] == 0o000777
    assert board.map.entries[0] == 0o1370000


def test_q22map_always_applied_to_dma_host():
    """Unlike the Unibus map (MMR3 BME), the Q22-CD map is always in use on a
    22-bit Q-Bus — no enable bit."""
    _cpu, board = make_machine("11/94", ram_words=0o200000)
    board.write_word(Q22_MAP_WINDOW_BASE + 0, 0o040000)     # block 0 -> PA 0o40000
    board.write_word(Q22_MAP_WINDOW_BASE + 4, 0o100000)     # block 1 -> PA 0o100000
    board.ram.write_word(0o40000, 0o6060)
    board.ram.write_word(0o100000, 0o7070)
    board.cycles_used = 0
    assert board.dma_host.read_word(0o000000) == 0o6060
    assert board.dma_host.read_word(0o1000000) == 0o7070     # block 1 via map
    assert board.cycles_used == 2                           # one stolen cycle/word


@pytest.mark.parametrize("machine", ["11/70", "11/94"])
def test_d_space_is_enabled_by_mmr3(machine):
    _cpu, board = make_machine(machine, ram_words=0o200000)
    assert board.mmu is not None
    for page in (0, 7):
        for apr in (0o172300, 0o172320):
            board.write_word(apr + 2 * page, 0o077406)      # KIPDR, KDPDR: read/write
    board.write_word(0o172356, 0o177600)                    # KIPAR7, KDPAR7: I/O page
    board.write_word(0o172376, 0o177600)
    board.write_word(0o172360, 0o2000)                      # KDPAR0 -> PA 0o200000
    board.write_word(0o177572, MMR0_MME)
    board.write_word(0o1000, 0o111)                         # still I space
    board.write_word(0o172516, MMR3_KDS)
    board.write_word(0o1000, 0o222)                         # now D space
    assert board.ram.read_word(0o1000) == 0o111
    assert board.ram.read_word(0o201000) == 0o222


def test_dcj11_strict_bus_errors():
    """DCJ11_STRICT: nonexistent memory AND odd-address word access both trap
    cleanly through the vector-000004 path (no LSI-11 byte-split quirk).
    (CPU-facing addresses on MMU machines are 16-bit virtual, so the
    nonexistent case uses a VA whose flat PA is past the small RAM.)"""
    _cpu, board = make_machine("11/94")
    with pytest.raises(BusInit):
        board.read_word(0o140000)                           # PA past RAM, below I/O alias
    with pytest.raises(BusInit):
        board.read_word(0o100001)                           # odd-address word
    with pytest.raises(BusInit):
        board.write_word(0o140000, 1)
