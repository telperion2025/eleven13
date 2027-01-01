# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
The 11/70 and J-11 MMU (spec §5.7): translation, the I/D space split, aborts and
traps, the status registers, the register windows, per-mode stack pointers, and
the instructions that use previous-mode space. test_simh_compare.py runs random
instructions through the same machinery against SIMH.
"""

from __future__ import annotations

import pytest

from pdp11.board import SystemBoard
from pdp11.cpu.mmu import (
    J11_MMU,
    MD_KER,
    MD_SUP,
    MD_USR,
    MMR0_MME,
    MMR0_NR,
    MMR0_PL,
    MMR0_RO,
    MMR0_TENB,
    MMR0_TRAP,
    MMR3_KDS,
    MMR3_M22E,
    MMR3_SDS,
    MMR3_UDS,
    MMU,
    PDR_A,
    PDR_ED,
    PDR_W,
    SPACE_D,
    SPACE_I,
    MMUAbort,
    apr_index,
)
from pdp11.cpu.registers import PSW, Reg
from pdp11.tests.cpu_golden import make_machine, one_step, step_n

FULL_PAGE = 0o077400
RW_PAGE = FULL_PAGE | 6


def _map_kernel(board: SystemBoard) -> None:
    """Kernel I and D space: page 0 -> physical 0, page 7 -> the I/O page."""
    for page, par in ((0, 0), (7, 0o177600)):
        for pdr_base, par_base in ((0o172300, 0o172340), (0o172320, 0o172360)):
            board.write_word(par_base + 2 * page, par)
            board.write_word(pdr_base + 2 * page, RW_PAGE)


def _mmu(page: int, par: int, pdr: int) -> tuple[MMU, int]:
    """An enabled 11/70 MMU with one kernel I-space page set up."""
    mmu = MMU()
    mmu.mmr0 = MMR0_MME
    mmu.mmr3 = MMR3_M22E
    index = apr_index(SPACE_I, MD_KER, page)
    mmu.par[index], mmu.pdr[index] = par, pdr
    return mmu, index


# -- translation -------------------------------------------------------------------

def test_mmu_off_is_flat() -> None:
    mmu = MMU()
    assert mmu.translate(0o100000, MD_KER) == 0o100000
    assert mmu.translate(0o177570, MD_KER) == 0o17777570        # the I/O page


def test_translate_and_written_bit() -> None:
    mmu, index = _mmu(0, 0o2000, RW_PAGE)
    assert mmu.translate(0o123, MD_KER) == 0o200123
    assert mmu.pdr[index] == RW_PAGE
    mmu.translate(0o123, MD_KER, is_write=True)
    assert mmu.pdr[index] == RW_PAGE | PDR_W


def test_18_and_22_bit_mapping() -> None:
    mmu, _ = _mmu(0, 0o177600, RW_PAGE)
    assert mmu.translate(0o123, MD_KER) == 0o17760123
    mmu.par[0] = 0o007600
    assert mmu.translate(0o123, MD_KER) == 0o00760123           # 22 bits: plain memory
    mmu.mmr3 = 0
    assert mmu.translate(0o123, MD_KER) == 0o17760123           # 18 bits: the I/O page


def test_page_length() -> None:
    mmu, _ = _mmu(1, 0, 0o001006)                                # 3 blocks, growing up
    assert mmu.translate(0o020277, MD_KER) == 0o277
    with pytest.raises(MMUAbort) as exc:
        mmu.translate(0o020300, MD_KER)
    assert exc.value.reason == MMR0_PL
    mmu, _ = _mmu(1, 0, 0o077006 | PDR_ED)                       # 2 blocks, growing down
    assert mmu.translate(0o037600, MD_KER) == 0o17600
    with pytest.raises(MMUAbort):
        mmu.translate(0o037577, MD_KER)


@pytest.mark.parametrize(("access", "read", "write"), [
    (0, MMR0_NR, MMR0_NR), (1, "trap", MMR0_RO), (2, None, MMR0_RO), (3, MMR0_NR, MMR0_NR),
    (4, "trap", "trap"), (5, None, "trap"), (6, None, None), (7, MMR0_NR, MMR0_NR)])
@pytest.mark.parametrize("is_write", [False, True])
def test_access_codes(access: int, read: int | str | None, write: int | str | None,
                      is_write: bool) -> None:
    mmu, index = _mmu(2, 0, FULL_PAGE | access)
    mmu.mmr0 |= MMR0_TENB
    expected = write if is_write else read
    if isinstance(expected, int):
        with pytest.raises(MMUAbort) as exc:
            mmu.translate(0o040000, MD_KER, is_write=is_write)
        assert exc.value.reason == expected
        assert mmu.mmr0 == MMR0_MME | MMR0_TENB | expected | index << 1
        assert mmu.pdr[index] & PDR_A
    else:
        assert mmu.translate(0o040000, MD_KER, is_write=is_write) == 0
        assert bool(mmu.mmr0 & MMR0_TRAP) == (expected == "trap")
        assert bool(mmu.pdr[index] & PDR_A) == (expected == "trap")


def test_j11_has_no_memory_management_traps() -> None:
    mmu = MMU(J11_MMU)
    mmu.mmr0 = MMR0_MME
    mmu.pdr[0] = FULL_PAGE | 4
    with pytest.raises(MMUAbort):
        mmu.translate(0, MD_KER)


def test_id_space_split() -> None:
    mmu = MMU()
    mmu.mmr0 = MMR0_MME
    mmu.pdr = [RW_PAGE] * 64
    for mode in (MD_KER, MD_SUP, MD_USR):
        mmu.par[apr_index(SPACE_D, mode, 0)] = 1
    mmu.mmr3 = MMR3_UDS | MMR3_KDS
    assert mmu.translate(0, MD_KER) == mmu.translate(0, MD_USR) == 0o100
    assert mmu.translate(0, MD_SUP) == 0
    assert mmu.translate(0, MD_KER, is_instruction=True) == 0


# -- register windows ----------------------------------------------------------------

def test_apr_and_mmr_windows() -> None:
    _cpu, board = make_machine("11/70")
    assert board.mmu is not None
    board.write_word(0o172340, 0o123456)                         # KIPAR0
    assert board.mmu.par[apr_index(SPACE_I, MD_KER, 0)] == 0o123456
    assert board.read_word(0o172340) == 0o123456
    board.write_word(0o177636, 0o177777)                         # UDPDR7
    assert board.mmu.pdr[apr_index(SPACE_D, MD_USR, 7)] == 0o077417   # A and W cleared
    board.write_word(0o172516, MMR3_SDS)
    assert board.mmu.mmr3 == MMR3_SDS
    _map_kernel(board)
    board.write_word(0o177572, MMR0_MME | MMR0_TENB)
    assert board.mmu.enabled
    board.write_word(0o177572, 0)
    assert not board.mmu.enabled


# -- aborts and traps in instructions ----------------------------------------------------

def test_abort_traps_through_250_and_can_be_restarted() -> None:
    cpu, board = make_machine("11/70", program=[0o012001], pc=0o100)      # MOV (R0)+,R1
    assert board.mmu is not None
    cpu.state.R[0] = 0o040000                                    # page 2 is not mapped
    _map_kernel(board)
    board.write_word(0o177572, MMR0_MME)
    board.ram.write_word(0o250, 0o1000)
    cpu.step()
    assert cpu.state.R[Reg.PC] == 0o1000
    assert board.ram.read_word(cpu.state.R[Reg.SP]) == 0o102     # PC after the fetch
    assert board.mmu.mmr0 & MMR0_NR
    assert (board.mmu.mmr0 & 0o176) >> 1 == apr_index(SPACE_I, MD_KER, 2)
    assert board.mmu.mmr2 == 0o100                               # the instruction's address
    assert board.mmu.mmr1 == 0o020                               # it added 2 to R0
    assert cpu.state.R[0] == 0o040002


def test_memory_management_trap_lets_the_instruction_finish() -> None:
    cpu, board = make_machine("11/70", program=[0o010110], pc=0o100)      # MOV R1,(R0)
    cpu.state.R[0], cpu.state.R[1] = 0o040000, 0o777
    _map_kernel(board)
    board.write_word(0o172304, FULL_PAGE | 5)                    # KIPDR2: trap on write
    board.write_word(0o177572, MMR0_MME | MMR0_TENB)
    board.ram.write_word(0o250, 0o1000)
    cpu.step()
    assert board.ram.read_word(0) == 0o777
    assert cpu.state.R[Reg.PC] == 0o1000


def test_abort_on_the_vector_halts() -> None:
    """The trap vector itself is unmapped: the CPU stops, as SIMH's does."""
    cpu, board = make_machine("11/70", program=[0o016001], pc=0o100)
    cpu.state.R[0] = 0o040000
    _map_kernel(board)
    board.write_word(0o172320, 0)                                # kernel D page 0: no access
    board.write_word(0o172516, MMR3_KDS)
    board.write_word(0o177572, MMR0_MME)
    step_n(cpu, 3)
    assert cpu.state.halted


# -- modes, banking, and the MMU instructions ------------------------------------

def test_per_mode_sp_banking() -> None:
    cpu, _board = make_machine("11/70")
    cpu.state.R[Reg.SP] = 0o1000
    cpu.state.sps[3] = 0o2000
    cpu.state.switch_mode(3, 0)
    assert cpu.state.R[Reg.SP] == 0o2000                     # user SP bank loaded
    cpu.state.switch_mode(0, 3)
    assert cpu.state.R[Reg.SP] == 0o1000                     # kernel SP restored
    cpu20, _b20 = make_machine("11/20")
    cpu20.state.R[Reg.SP] = 0o1000
    cpu20.state.switch_mode(3, 0)                            # no banking on 11/20
    assert cpu20.state.R[Reg.SP] == 0o1000


def test_psw_mode_bits_11_70_vs_11_20() -> None:
    cpu, board = make_machine("11/70")
    board.write_word(0o177776, 0o140000)                     # PSW <- current mode 3
    assert (cpu.state.psw.value & PSW.Curr_MODE) == 0o140000
    cpu20, board20 = make_machine("11/20")
    board20.write_word(0o177776, 0o140000)
    assert (cpu20.state.psw.value & PSW.Curr_MODE) == 0      # dropped without MMU


def test_spl_sets_ipl_1170_noop_1120() -> None:
    cpu, _ = one_step([0o000237], profile_key="11/70")       # SPL 7
    assert (cpu.state.psw.value & PSW.IPL_MASK) == 0o340
    cpu20, _ = one_step([0o000237], profile_key="11/20")     # KD11-B no-op
    assert (cpu20.state.psw.value & PSW.IPL_MASK) == 0


def test_mtps_mfps_byte() -> None:
    cpu, _ = make_machine("11/94", program=[0o106400, 0o106701], pc=0o100)  # MTPS R0 ; MFPS R1
    cpu.state.R[0] = 0o000252
    step_n(cpu, 2)
    assert cpu.state.psw.value & 0o377 == 0o250             # MFPS clears V
    assert cpu.state.R[1] == 0o177652                        # MFPS sign-extends


def test_mark_frame() -> None:
    cpu, board = make_machine("11/70", program=[0o006402], pc=0o100, sp=0o1000)  # MARK 2
    cpu.state.R[5] = 0o2000
    board.ram.write_word(0o106, 0o777)
    cpu.step()
    assert cpu.state.R[Reg.PC] == 0o2000                     # PC <- R5
    assert cpu.state.R[5] == 0o777                           # R5 <- (SP)+
    assert cpu.state.R[Reg.SP] == 0o110                      # SP = PC + 2*nn, popped


def test_mfpi_reads_previous_mode_space() -> None:
    cpu, board = make_machine("11/70", ram_words=0o200000,
                              program=[0o006537, 0o2000], pc=0o100)       # MFPI @#2000
    _map_kernel(board)
    board.write_word(0o177640, 0o2000)                       # UIPAR0 -> PA 0o200000
    board.write_word(0o177600, RW_PAGE)                      # UIPDR0
    board.write_word(0o177572, MMR0_MME)
    board.ram.write_word(0o202000, 0o777)
    cpu.state.psw.value = 0o030000                           # previous mode = user
    cpu.step()
    assert board.ram.read_word(cpu.state.R[Reg.SP]) == 0o777 # pushed on the kernel stack
