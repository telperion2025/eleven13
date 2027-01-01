# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
Jump and subroutine instructions (spec §3 layout; Processor Handbook):
JMP 0o0001dd, JSR 0o004rdd, RTS 0o00500r, EMT 0o104000-0o104377,
TRAP 0o104400-0o104777.

JMP with destination mode 0 (register) is not a legal jump and traps, through
000010 or 000004 depending on the machine. JSR links: the
destination operand is resolved, the old register is pushed on the stack,
R[reg] receives the return address (PC after the operand words), and PC
takes the destination EA. EMT/TRAP vector through 000030/000034 with the
PC after the instruction word (the low byte of the EMT/TRAP word is an
argument carried inside the instruction, not a fetched word).
"""

from __future__ import annotations

from pdp11.cpu import traps
from pdp11.cpu.core import CPU, opcode, resolve_operand
from pdp11.cpu.registers import Reg
from pdp11.cpu.trap_requests import TRAP_EMT, TRAP_ILL, TRAP_PRV, TRAP_TRAP


def _jump_target(cpu: CPU, dst_spec: int) -> int:
    """Where JMP or JSR goes. For (R)+ the 11/20 uses R after the increment."""
    assert cpu.bus is not None
    ea = resolve_operand(cpu.state, cpu.bus, dst_spec)
    if cpu.profile.jump_uses_incremented and dst_spec & 0o70 == 0o20:
        return cpu.state.R[dst_spec & 0o7]
    return ea


def _jump_to_register(cpu: CPU) -> None:
    """JMP/JSR to a register: vector 4 on the smaller machines, 10 on others."""
    traps.trap(cpu, TRAP_PRV if cpu.profile.register_jump_vector == 0o4 else TRAP_ILL)


@opcode(0o000100, mask=0o177700, fmt="dst")         # JMP 0o0001dd
def instr_JMP(cpu: CPU) -> None:
    """JMP dst: PC <- effective address of dst. A register has no address, so
    mode 0 traps."""
    dst_spec = cpu.last_op_word & 0o77
    bus = cpu.bus
    assert bus is not None
    if (dst_spec & 0o70) == 0:                        # mode 0: no memory target
        _jump_to_register(cpu)
        return
    cpu.state.R[Reg.PC] = _jump_target(cpu, dst_spec)


@opcode(0o004000, mask=0o177000, fmt="jsr")         # JSR 0o004rdd
def instr_JSR(cpu: CPU) -> None:
    """JSR r,dst: -(SP)<-R[r]; R[r]<-PC; PC<-EA(dst). Mode 0 dest reserved."""
    link_reg = (cpu.last_op_word >> 6) & 0o07         # JSR 0o004RDD: R in bits 8-6
    dst_spec = cpu.last_op_word & 0o77                # dest specifier embedded in the word
    st = cpu.state
    bus = cpu.bus
    assert bus is not None
    if (dst_spec & 0o70) == 0:
        _jump_to_register(cpu)
        return
    target = _jump_target(cpu, dst_spec)              # may fetch an index word (advances PC)
    traps.push_word(cpu, st.R[link_reg])              # read AFTER: for JSR PC it is the return PC
    st.R[link_reg] = st.R[Reg.PC]                     # link = PC AFTER the operand words
    st.R[Reg.PC] = target


@opcode(0o000200, mask=0o177770, fmt="rts")         # RTS 0o0002 0r (bits 5-3 zero)
def instr_RTS(cpu: CPU) -> None:
    """RTS r: PC <- R[r]; R[r] <- (SP)+  (return from subroutine)."""
    reg = cpu.last_op_word & 0o07
    st = cpu.state
    st.R[Reg.PC] = st.R[reg]
    st.R[reg] = traps.pop_word(cpu)


@opcode(0o104000, mask=0o177400, fmt="none")        # EMT 0o104xxx
def instr_EMT(cpu: CPU) -> None:
    """EMT: trap through vector 000030; low byte is the EMT argument."""
    traps.trap(cpu, TRAP_EMT)


@opcode(0o104400, mask=0o177400, fmt="none")        # TRAP 0o104xxx (>= 0o104400)
def instr_TRAP(cpu: CPU) -> None:
    """TRAP: trap through vector 000034; low byte is the TRAP argument."""
    traps.trap(cpu, TRAP_TRAP)
