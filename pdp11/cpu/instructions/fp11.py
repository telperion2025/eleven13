# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
FP11 floating-point instruction group (spec §3 layout; §5.8): opcodes 170000-177777.
IR<11:8> selects the operation, IR<7:6> an accumulator AC0-AC3, IR<5:0> the
other operand.

    1700dd  CFCC 170000, SETF 170001, SETI 170002, SETD 170011, SETL 170012
    1701ss  LDFPS    1702dd  STFPS    1703dd  STST
    1704dd  CLRf     1705dd  TSTf     1706dd  ABSf     1707dd  NEGf
    171(0+ac)ss  MULf     171(4+ac)ss  MODf
    172(0+ac)ss  ADDf     172(4+ac)ss  LDf
    173(0+ac)ss  SUBf     173(4+ac)ss  CMPf
    174(0+ac)dd  STf      174(4+ac)ss  DIVf
    175(0+ac)dd  STEXP    175(4+ac)dd  STCfi
    176(0+ac)dd  STCff'   176(4+ac)ss  LDEXP
    177(0+ac)ss  LDCif    177(4+ac)ss  LDCff'

Mode 0 names an accumulator AC0-AC5 for a floating operand (AC6 and AC7 are
illegal) and a general register for an integer operand. (Rn)+ and -(Rn) step by
the operand's length: 4 bytes for F, 8 for D, 2 or 4 for an integer. An
immediate is always one word, the most significant one.

An exception sets FPS <15>, FEC and FEA and traps through 244 after the
instruction. Illegal operands, division by zero and (when enabled) undefined
variables stop the instruction before it changes anything. FP11.exception()
has the enabling rules; without an FPU the whole group is reserved.
"""

from __future__ import annotations

from collections.abc import Callable

from pdp11.bus.abstract_bus import BusInit
from pdp11.cpu import traps
from pdp11.cpu.core import CPU, PC_OPERANDS, SIGN_BIT, WORD_MASK, opcode, read_op, resolve_operand
from pdp11.cpu.core import write_op as write_word_op
from pdp11.cpu.fp11 import (
    BIAS,
    FEC_DZRO,
    FEC_ICVT,
    FEC_OP,
    FEC_OVFLO,
    FEC_UNDFV,
    FEC_UNFLO,
    FP11,
    FPS_C,
    FPS_CC,
    FPS_D,
    FPS_L,
    FPS_N,
    FPS_RW,
    FPS_T,
    FPS_V,
    FPS_Z,
    SIGN,
    Result,
    exponent,
)
from pdp11.cpu.registers import Reg
from pdp11.cpu.trap_requests import TRAP_FPE

IMMEDIATE = 0o27


class _Stopped(BusInit):
    """An FP exception ends the instruction. The FP trap, if any, is requested
    separately, so this asks for none."""

    def __init__(self) -> None:
        super().__init__("floating-point exception", request=0)


def _address(cpu: CPU, spec: int, length: int) -> int:
    """Address of a memory operand of `length` bytes. Like resolve_operand(),
    except that (Rn)+ and -(Rn) step by the length."""
    mode, reg = spec >> 3, spec & 7
    if mode not in (2, 4) or reg == Reg.PC:
        assert cpu.bus is not None
        return resolve_operand(cpu.state, cpu.bus, spec)
    st = cpu.state
    old = st.R[reg]
    new = (old + length if mode == 2 else old - length) & WORD_MASK
    st.R[reg] = new
    st.note_register_change(reg, length if mode == 2 else -length)
    if mode == 2:
        return old
    if reg == Reg.SP:
        traps.check_stack(cpu, new)
    return new


def _read_words(cpu: CPU, spec: int, address: int, count: int) -> int:
    """Read an operand's words, most significant first. An immediate has one
    word; the rest read as zero."""
    bus = cpu.bus
    assert bus is not None
    fetch = spec in PC_OPERANDS
    value = 0
    for i in range(count):
        word = 0
        if i == 0 or spec != IMMEDIATE:
            word = bus.read_word((address + 2 * i) & WORD_MASK, fetch=fetch)
        value = value << 16 | word
    return value


def _write_words(cpu: CPU, spec: int, address: int, count: int, value: int) -> None:
    bus = cpu.bus
    assert bus is not None
    fetch = spec in PC_OPERANDS
    for i in range(1 if spec == IMMEDIATE else count):
        word = value >> 16 * (count - 1 - i) & WORD_MASK
        bus.write_word((address + 2 * i) & WORD_MASK, word, fetch=fetch)


def _fp_address(cpu: CPU, spec: int, double: bool) -> int:
    """Where a floating operand is: an accumulator number or an address."""
    if spec >= 0o10:
        return _address(cpu, spec, 8 if double else 4)
    if spec >= 6:
        cpu.state.fp.exception(FEC_OP)
        raise _Stopped
    return spec


def _read_fp(cpu: CPU, spec: int, where: int, double: bool) -> int:
    fp = cpu.state.fp
    if spec < 0o10:
        return fp.load(where, double)
    number = _read_words(cpu, spec, where, 4 if double else 2)
    if not double:
        number <<= 32
    if number & SIGN and not exponent(number) and fp.exception(FEC_UNDFV):
        raise _Stopped
    return number


def _write_fp(cpu: CPU, spec: int, where: int, double: bool, number: int) -> None:
    if spec < 0o10:
        cpu.state.fp.store(where, number, double)
    else:
        _write_words(cpu, spec, where, 4 if double else 2, number if double else number >> 32)


def _clean(number: int) -> int:
    """A number with exponent 0 is zero whatever its other bits say."""
    return number if exponent(number) else 0


def _special(cpu: CPU, ac: int, spec: int) -> None:
    """170xxx: status register and mode instructions."""
    st, bus = cpu.state, cpu.bus
    assert bus is not None
    fp = st.fp
    ir = cpu.last_op_word
    if ac == 1:                                             # LDFPS
        fp.fps = read_op(cpu, spec, resolve_operand(st, bus, spec), False) & FPS_RW
    elif ac == 2:                                           # STFPS
        write_word_op(cpu, spec, resolve_operand(st, bus, spec), fp.fps, False)
    elif ac == 3:                                           # STST
        if spec < 0o10:
            st.R[spec] = fp.fec
        else:
            _write_words(cpu, spec, _address(cpu, spec, 4), 2, fp.fec << 16 | fp.fea)
    elif ir == 0o170000:                                    # CFCC
        st.psw.value = (st.psw.value & ~FPS_CC) | (fp.fps & FPS_CC)
    elif ir == 0o170001:                                    # SETF
        fp.fps &= ~FPS_D
    elif ir == 0o170002:                                    # SETI
        fp.fps &= ~FPS_L
    elif ir == 0o170011:                                    # SETD
        fp.fps |= FPS_D
    elif ir == 0o170012:                                    # SETL
        fp.fps |= FPS_L
    else:
        fp.exception(FEC_OP)


def _single(cpu: CPU, ac: int, spec: int) -> None:
    """CLRf, TSTf, ABSf, NEGf."""
    fp = cpu.state.fp
    double = bool(fp.fps & FPS_D)
    where = _fp_address(cpu, spec, double)
    if ac == 0:
        number = 0
    else:
        number = _read_fp(cpu, spec, where, double)
    if ac == 1:
        fp.set_cc(number)
        return
    number = _clean(number)
    if number:
        number = number & ~SIGN if ac == 2 else number ^ SIGN
    _write_fp(cpu, spec, where, double, number)
    fp.set_cc(number)


def _divide(fp: FP11, a: int, b: int) -> Result:
    if not exponent(b):
        fp.exception(FEC_DZRO)
        raise _Stopped
    return fp.divide(a, b)


_ARITHMETIC: dict[int, Callable[[FP11, int, int], Result]] = {
    0o02: FP11.multiply, 0o04: FP11.add, 0o06: FP11.subtract, 0o11: _divide}


def _arithmetic(cpu: CPU, ac: int, spec: int) -> None:
    """MULf, ADDf, SUBf, DIVf: AC <- AC op source."""
    fp = cpu.state.fp
    double = bool(fp.fps & FPS_D)
    source = _read_fp(cpu, spec, _fp_address(cpu, spec, double), double)
    result, overflow = _ARITHMETIC[cpu.last_op_word >> 8 & 0o17](fp, fp.load(ac, double), source)
    fp.store(ac, result, double)
    fp.set_cc(result, overflow)


def _modf(cpu: CPU, ac: int, spec: int) -> None:
    """MODf: AC <- fraction part of AC * source, AC|1 <- integer part."""
    fp = cpu.state.fp
    double = bool(fp.fps & FPS_D)
    source = _read_fp(cpu, spec, _fp_address(cpu, spec, double), double)
    integer, fraction, overflow = fp.multiply_split(fp.load(ac, double), source)
    fp.store(ac | 1, integer, double)
    fp.store(ac, fraction, double)
    fp.set_cc(fraction, overflow)


def _ldf(cpu: CPU, ac: int, spec: int) -> None:
    fp = cpu.state.fp
    double = bool(fp.fps & FPS_D)
    number = _read_fp(cpu, spec, _fp_address(cpu, spec, double), double)
    fp.store(ac, number, double)
    fp.set_cc(number)


def _stf(cpu: CPU, ac: int, spec: int) -> None:
    """STf leaves the condition codes alone."""
    fp = cpu.state.fp
    double = bool(fp.fps & FPS_D)
    number = fp.load(ac, double)
    _write_fp(cpu, spec, _fp_address(cpu, spec, double), double, number)


def _cmpf(cpu: CPU, ac: int, spec: int) -> None:
    """CMPf: condition codes of source - AC. Two zeros clear the AC."""
    fp = cpu.state.fp
    double = bool(fp.fps & FPS_D)
    source = _clean(_read_fp(cpu, spec, _fp_address(cpu, spec, double), double))
    number = _clean(fp.load(ac, double))
    fp.fps = (fp.fps & ~FPS_CC) | fp.compare_cc(source, number)
    if not source and not number:
        fp.store(ac, 0, double)


def _stexp(cpu: CPU, ac: int, spec: int) -> None:
    """STEXP: store the unbiased exponent."""
    st = cpu.state
    assert cpu.bus is not None
    exp = (exponent(st.fp.ac[ac]) - BIAS) & WORD_MASK
    codes = (FPS_N if exp & SIGN_BIT else 0) | (FPS_Z if not exp else 0)
    st.psw.value = (st.psw.value & ~FPS_CC) | codes
    st.fp.fps = (st.fp.fps & ~FPS_CC) | codes
    write_word_op(cpu, spec, resolve_operand(st, cpu.bus, spec), exp, False)


def _ldexp(cpu: CPU, ac: int, spec: int) -> None:
    """LDEXP: replace the exponent of AC."""
    st, fp = cpu.state, cpu.state.fp
    assert cpu.bus is not None
    exp = read_op(cpu, spec, resolve_operand(st, cpu.bus, spec), False)
    double = bool(fp.fps & FPS_D)
    number = (fp.load(ac, double) & ~(0o377 << 55)) | ((exp + BIAS) & 0o377) << 55
    overflow = 0
    if 0o177 < exp < SIGN_BIT:
        overflow = FPS_V
        if not fp.exception(FEC_OVFLO):
            number = 0
    elif SIGN_BIT <= exp <= 0o177600 and not fp.exception(FEC_UNFLO):
        number = 0
    fp.store(ac, number, double)
    fp.set_cc(number, overflow)


def _ldcif(cpu: CPU, ac: int, spec: int) -> None:
    """LDCif: load an integer. A register supplies the high word of a long."""
    fp = cpu.state.fp
    is_long = bool(fp.fps & FPS_L)
    if spec < 0o10:
        value = cpu.state.R[spec] << 16
    else:
        value = _read_words(cpu, spec, _address(cpu, spec, 4 if is_long else 2),
                            2 if is_long else 1)
        if not is_long:
            value <<= 16
    number = fp.from_integer(value, is_long)
    fp.store(ac, number, bool(fp.fps & FPS_D))
    fp.set_cc(number)


def _stcfi(cpu: CPU, ac: int, spec: int) -> None:
    """STCfi: store as an integer; C when it does not fit. Sets the CPU's
    condition codes as well as the FPS ones."""
    st, fp = cpu.state, cpu.state.fp
    is_long = bool(fp.fps & FPS_L)
    value, fits = fp.to_integer(fp.load(ac, bool(fp.fps & FPS_D)), is_long)
    codes = (FPS_N if value & 0x80000000 else 0) | (FPS_Z if not value else 0)
    if not fits:
        codes |= FPS_C
        fp.exception(FEC_ICVT)
    st.psw.value = (st.psw.value & ~FPS_CC) | codes
    fp.fps = (fp.fps & ~FPS_CC) | codes
    if spec < 0o10:
        st.R[spec] = value >> 16
    elif is_long:
        _write_words(cpu, spec, _address(cpu, spec, 4), 2, value)
    else:
        _write_words(cpu, spec, _address(cpu, spec, 2), 1, value >> 16)


def _ldcff(cpu: CPU, ac: int, spec: int) -> None:
    """LDCff': load a number of the other precision."""
    fp = cpu.state.fp
    double = bool(fp.fps & FPS_D)
    number = _clean(_read_fp(cpu, spec, _fp_address(cpu, spec, not double), not double))
    overflow = 0
    if not fp.fps & (FPS_D | FPS_T):
        number, overflow = fp.round_to_f(number)
    fp.store(ac, number, double)
    fp.set_cc(number, overflow)


def _stcff(cpu: CPU, ac: int, spec: int) -> None:
    """STCff': store in the other precision."""
    fp = cpu.state.fp
    double = bool(fp.fps & FPS_D)
    number = _clean(fp.load(ac, double))
    overflow = 0
    if fp.fps & (FPS_D | FPS_T) == FPS_D:
        number, overflow = fp.round_to_f(number)
    _write_fp(cpu, spec, _fp_address(cpu, spec, not double), not double, number)
    fp.set_cc(number, overflow)


_OPERATIONS: tuple[Callable[[CPU, int, int], None], ...] = (
    _special, _single, _arithmetic, _modf, _arithmetic, _ldf, _arithmetic, _cmpf,
    _stf, _arithmetic, _stexp, _stcfi, _stcff, _ldexp, _ldcif, _ldcff)


@opcode(0o170000, mask=0o170000, caps="FPU", fmt="none")
def instr_FP11(cpu: CPU) -> None:
    """The whole FP11 group (see the module docstring)."""
    ir = cpu.last_op_word
    fp = cpu.state.fp
    fp.instruction_pc = cpu.last_instr_addr
    fp.trap_requested = False
    try:
        _OPERATIONS[ir >> 8 & 0o17](cpu, ir >> 6 & 3, ir & 0o77)
    finally:
        if fp.trap_requested:
            traps.trap(cpu, TRAP_FPE)
