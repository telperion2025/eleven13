# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
The FP11 floating-point unit (spec §5.8): arithmetic in cpu/fp11.py and the
17xxxx instructions on the 11/70. The expected values come from the PDP-11
Processor Handbook's number format; test_simh_compare.py covers the corners.

In memory the word with the sign and exponent comes first: 1.0 is 040200, 0.
"""

from __future__ import annotations

from collections.abc import Sequence
from fractions import Fraction

import pytest

from pdp11.board import SystemBoard
from pdp11.cpu.core import CPU
from pdp11.cpu.fp11 import (
    FEC_DZRO,
    FEC_ICVT,
    FEC_OP,
    FEC_OVFLO,
    FEC_UNDFV,
    FEC_UNFLO,
    FP11,
    FPS_D,
    FPS_ER,
    FPS_IC,
    FPS_ID,
    FPS_IU,
    FPS_IUV,
    FPS_IV,
    FPS_L,
    FPS_N,
    FPS_T,
    FPS_V,
    FPS_Z,
)
from pdp11.cpu.registers import PSW
from pdp11.tests.cpu_golden import fp_number, fp_value, make_machine, one_step, step_n

CFCC, SETF, SETI, SETD, SETL = 0o170000, 0o170001, 0o170002, 0o170011, 0o170012
LDFPS, STFPS, STST = 0o170100, 0o170200, 0o170300
CLRF, TSTF, ABSF, NEGF = 0o170400, 0o170500, 0o170600, 0o170700
MULF, MODF, ADDF, LDF = 0o171000, 0o171400, 0o172000, 0o172400
SUBF, CMPF, STF, DIVF = 0o173000, 0o173400, 0o174000, 0o174400
STEXP, STCFI, STCFD, LDEXP = 0o175000, 0o175400, 0o176000, 0o176400
LDCIF, LDCDF = 0o177000, 0o177400
AT = 0o37                        # @#address operand
HALT = 0

FP_VECTOR, HANDLER = 0o244, 0o500


def fp_machine(program: Sequence[int], data: dict[int, float] | None = None,
               fps: int = 0) -> tuple[CPU, SystemBoard]:
    """An 11/70 with `program` at 0o100, D-format numbers in memory, and the
    floating-point vector pointing at a HALT."""
    cpu, board = make_machine("11/70", program=[*program, HALT], pc=0o100)
    board.ram.write_word(FP_VECTOR, HANDLER)
    for addr, x in (data or {}).items():
        number = fp_number(x)
        for i in range(4):
            board.ram.write_word(addr + 2 * i, number >> 48 - 16 * i & 0o177777)
    cpu.state.fp.fps = fps
    return cpu, board


def ac(cpu: CPU, index: int = 0) -> Fraction:
    return fp_value(cpu.state.fp.load(index, bool(cpu.state.fp.fps & FPS_D)))


# -- the format --------------------------------------------------------------------

def test_format() -> None:
    assert fp_number(1.0) == 0o040200 << 48
    assert fp_number(-0.75) == 0o140100 << 48
    assert fp_value(0o040200 << 48) == 1
    assert fp_value(0) == 0


# -- arithmetic ----------------------------------------------------------------------

def test_rounding_and_truncation() -> None:
    fp = FP11()
    third, _ = fp.divide(fp_number(1.0), fp_number(3.0))
    fp.fps = FPS_T
    truncated, _ = fp.divide(fp_number(1.0), fp_number(3.0))
    assert fp_value(truncated & 0xFFFFFFFF << 32) < Fraction(1, 3) < fp_value(
        third & 0xFFFFFFFF << 32)
    fp.fps = FPS_D
    precise, _ = fp.divide(fp_number(1.0), fp_number(3.0))
    assert abs(fp_value(precise) - Fraction(1, 3)) < Fraction(1, 1 << 56)


def test_exception_recording() -> None:
    fp = FP11()
    fp.instruction_pc = 0o1234
    assert not fp.exception(FEC_OVFLO)                  # not enabled: ignored
    assert fp.fps == 0 and not fp.trap_requested
    assert fp.exception(FEC_DZRO)                       # always counts
    assert (fp.fec, fp.fea, fp.fps) == (FEC_DZRO, 0o1234, FPS_ER)
    assert fp.trap_requested
    fp.trap_requested = False
    fp.fps = FPS_ID | FPS_IV
    assert fp.exception(FEC_OVFLO)                      # recorded, but no trap
    assert fp.fec == FEC_OVFLO and not fp.trap_requested


# -- instructions ----------------------------------------------------------------------

@pytest.mark.parametrize("mode", [SETF, SETD])
@pytest.mark.parametrize(("op", "result"), [
    (ADDF, 10), (SUBF, 4), (MULF, 21), (DIVF, Fraction(7, 3)), (LDF, 3)])
def test_arithmetic(mode: int, op: int, result: Fraction | int) -> None:
    cpu, _ = fp_machine([mode, LDF | AT, 0o2000, op | AT, 0o2010], {0o2000: 7.0, 0o2010: 3.0})
    step_n(cpu, 3)
    assert abs(ac(cpu) - result) < Fraction(1, 1 << (54 if mode == SETD else 22))
    assert not cpu.state.fp.fps & (FPS_N | FPS_Z | FPS_V)


def test_stf_word_order() -> None:
    cpu, board = fp_machine([SETD, LDF | AT, 0o2000, STF | AT, 0o3000], {0o2000: 1 / 3})
    step_n(cpu, 3)
    assert [board.ram.read_word(a) for a in range(0o3000, 0o3010, 2)] == [
        board.ram.read_word(a) for a in range(0o2000, 0o2010, 2)]
    assert board.ram.read_word(0o3000) == 0o037652      # sign and exponent first


def test_f_store_writes_two_words() -> None:
    cpu, board = fp_machine([SETF, LDF | AT, 0o2000, STF | AT, 0o3000], {0o2000: 1.5})
    board.ram.write_word(0o3004, 0o777)
    step_n(cpu, 3)
    assert [board.ram.read_word(a) for a in (0o3000, 0o3002, 0o3004)] == [0o040300, 0, 0o777]


def test_modf_puts_integer_in_the_next_accumulator() -> None:
    cpu, _ = fp_machine([SETF, LDF | AT, 0o2000, MODF | AT, 0o2010], {0o2000: 2.5, 0o2010: 1.5})
    step_n(cpu, 3)
    assert (ac(cpu, 0), ac(cpu, 1)) == (Fraction(3, 4), 3)


def test_compare_is_source_minus_accumulator() -> None:
    cpu, _ = fp_machine([SETF, LDF | AT, 0o2000, CMPF | AT, 0o2010, CMPF | AT, 0o2000],
                        {0o2000: 2.0, 0o2010: 1.0})
    step_n(cpu, 3)
    assert cpu.state.fp.fps & (FPS_N | FPS_Z) == FPS_N
    step_n(cpu, 1)
    assert cpu.state.fp.fps & (FPS_N | FPS_Z) == FPS_Z


def test_abs_neg_tst_clr_and_cfcc() -> None:
    cpu, _ = fp_machine([SETF, LDF | AT, 0o2000, ABSF, NEGF, TSTF, CFCC, CLRF], {0o2000: -1.0})
    step_n(cpu, 3)
    assert ac(cpu) == 1
    step_n(cpu, 1)
    assert ac(cpu) == -1
    step_n(cpu, 2)
    assert cpu.state.psw.get(PSW.N) and not cpu.state.psw.get(PSW.Z)
    step_n(cpu, 1)
    assert ac(cpu) == 0 and cpu.state.fp.fps & FPS_Z


def test_stexp_and_ldexp() -> None:
    # 8.0 = 0.1 (binary) * 2**4
    cpu, _ = fp_machine([SETF, LDF | AT, 0o2000, STEXP | 1, LDEXP | 2], {0o2000: 8.0})
    cpu.state.R[2] = 0o177777                           # -1: 0.5 * 2**-1
    step_n(cpu, 3)
    assert cpu.state.R[1] == 4
    step_n(cpu, 1)
    assert ac(cpu) == Fraction(1, 4)


@pytest.mark.parametrize("value", [42, -42, 0, 32767])
def test_integer_conversion(value: int) -> None:
    cpu, _ = fp_machine([SETF, SETI, LDCIF | 1, STCFI | 2])
    cpu.state.R[1] = value & 0o177777
    step_n(cpu, 3)
    assert ac(cpu) == value
    step_n(cpu, 1)
    assert cpu.state.R[2] == value & 0o177777


def test_long_integer_conversion() -> None:
    cpu, board = fp_machine([SETD, SETL, LDCIF | AT, 0o2000, STCFI | AT, 0o3000])
    board.ram.write_word(0o2000, 0o177775)              # high word first
    board.ram.write_word(0o2002, 0o1234)
    step_n(cpu, 3)
    assert ac(cpu) == (0o177775 - 0o200000) * 65536 + 0o1234
    step_n(cpu, 1)
    assert (board.ram.read_word(0o3000), board.ram.read_word(0o3002)) == (0o177775, 0o1234)


def test_precision_conversion() -> None:
    cpu, board = fp_machine(
        [SETD, LDF | AT, 0o2000, STCFD | AT, 0o3000, LDCDF | 0o100 | AT, 0o3000], {0o2000: 1 / 3})
    step_n(cpu, 4)
    assert ac(cpu, 1) == fp_value(fp_number(1 / 3) + (1 << 31) & 0xFFFFFFFF << 32)
    assert board.ram.read_word(0o3004) == 0             # only two words stored


def test_fps_instructions() -> None:
    cpu, _ = fp_machine([LDFPS | 0, SETF, SETI, STFPS | 1, SETD, SETL, STFPS | 2, STST | 3])
    cpu.state.R[0] = 0o177777
    cpu.state.fp.fec = FEC_DZRO
    step_n(cpu, 8)
    assert cpu.state.R[1] == 0o147757 & ~(FPS_D | FPS_L)     # unused bits read as zero
    assert cpu.state.R[2] == 0o147757
    assert cpu.state.R[3] == FEC_DZRO


# -- exceptions ------------------------------------------------------------------------

@pytest.mark.parametrize(("program", "data", "enable", "code"), [
    ([DIVF | AT, 0o2010], {0o2000: 1.0, 0o2010: 0.0}, 0, FEC_DZRO),
    ([MULF | AT, 0o2010], {0o2000: 2.0**100, 0o2010: 2.0**100}, FPS_IV, FEC_OVFLO),
    ([MULF | AT, 0o2010], {0o2000: 2.0**-100, 0o2010: 2.0**-100}, FPS_IU, FEC_UNFLO),
    ([STCFI | 1], {0o2000: 100000.0}, FPS_IC, FEC_ICVT),
    ([LDF | AT, 0o2020], {0o2000: 1.0}, FPS_IUV, FEC_UNDFV),
    ([STF | 7], {0o2000: 1.0}, 0, FEC_OP),              # there is no AC7
])
def test_exception_traps_through_244(program: list[int], data: dict[int, float],
                                     enable: int, code: int) -> None:
    cpu, board = fp_machine([LDF | AT, 0o2000, *program], data, fps=enable)
    board.ram.write_word(0o2020, 0o100000)              # -0: the undefined variable
    step_n(cpu, 1)
    before = cpu.state.fp.ac[0]
    step_n(cpu, 1)
    assert cpu.state.R[7] == HANDLER
    fp = cpu.state.fp
    assert (fp.fec, fp.fea) == (code, 0o104) and fp.fps & FPS_ER
    if code == FEC_DZRO:
        assert fp.ac[0] == before


@pytest.mark.parametrize("scale", [2.0**100, 2.0**-100])
def test_out_of_range_is_zero_when_not_enabled(scale: float) -> None:
    cpu, _ = fp_machine([LDF | AT, 0o2000, MULF | AT, 0o2000], {0o2000: scale})
    step_n(cpu, 2)
    assert cpu.state.R[7] == 0o110 and ac(cpu) == 0
    assert bool(cpu.state.fp.fps & FPS_V) == (scale > 1)


def test_fp_opcodes_reserved_on_11_20() -> None:
    cpu, _board = one_step([0o170000], mem={0o010: 0o500, 0o012: 0}, profile_key="11/20")
    assert cpu.state.R[7] == 0o500                      # reserved trap through 000010
