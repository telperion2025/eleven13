# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
Trap dispatch: vector lookup, PSW/PC save and restore (spec §5.5).

A trap is the PDP-11's subroutine-call-to-the-operating-system mechanism: the
CPU loads a new PC and PSW from a vector in low memory and pushes the old PSW,
then the old PC, on the stack the new PSW selects.

An instruction that traps calls trap() and returns; an access that fails raises
BusInit. Either way a request bit is set (cpu/trap_requests.py), and CPU.step
takes the most important request once the instruction is over. The PC pushed is
always the current one, past every word fetched so far.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pdp11.bus.abstract_bus import BusInit
from pdp11.config.profiles import StackLimit
from pdp11.cpu.registers import PSW, STACK_RED, STACK_YELLOW, Reg
from pdp11.cpu.trap_requests import (
    CPUERR_RED,
    CPUERR_YELLOW,
    TRAP_ILL,
    TRAP_PWRFL,
    TRAP_RED,
    TRAP_TABLE,
    TRAP_YEL,
)
from pdp11.errors import EmulationError

if TYPE_CHECKING:  # pragma: no cover — typing only, avoids a runtime cycle
    from pdp11.cpu.core import CPU, MemoryInterface

KERNEL = 0


def _bus(cpu: CPU) -> MemoryInterface:
    """The CPU's memory interface; traps cannot run without a bus attached."""
    bus = cpu.bus
    if bus is None:
        raise EmulationError("trap with no bus attached: board must inject MemoryInterface")
    return bus


def trap(cpu: CPU, request: int) -> None:
    """Ask for a trap at the end of the current instruction."""
    cpu.state.trap_requests |= request


def reserved_instruction(cpu: CPU) -> None:
    """Illegal/reserved opcode: vector 000010 (§5.5)."""
    trap(cpu, TRAP_ILL)


def power_fail(cpu: CPU) -> None:
    """Power-fail / power-restore: trap through vector 000024 (§5.5), taken
    before the next instruction."""
    trap(cpu, TRAP_PWRFL)


def push_word(cpu: CPU, value: int) -> None:
    """Push a word on the current stack: -(SP) then store."""
    st = cpu.state
    sp = (st.R[Reg.SP] - 2) & 0o177777
    st.R[Reg.SP] = sp
    st.note_register_change(Reg.SP, -2)
    _bus(cpu).write_word(sp, value & 0o177777)
    check_stack(cpu, sp)


def pop_word(cpu: CPU) -> int:
    """Pop a word from the current stack: load (SP)+."""
    st = cpu.state
    sp = st.R[Reg.SP]
    value = _bus(cpu).read_word(sp)
    st.R[Reg.SP] = (sp + 2) & 0o177777
    return value


def check_stack(cpu: CPU, sp: int) -> None:
    """The kernel stack must stay above the limit (400, or the stack limit
    register plus 400). Just below it the instruction completes and then traps
    (yellow zone). On the 11/70, further down it is aborted and the CPU starts
    an emergency stack at 4 (red zone)."""
    st = cpu.state
    if sp >= st.stack_limit + STACK_YELLOW or st.mode != KERNEL:
        return
    model = cpu.profile.stack_limit
    if model is StackLimit.NONE:
        return
    if model is StackLimit.FIXED or sp >= st.stack_limit + STACK_RED:
        st.trap_requests |= TRAP_YEL
        st.cpu_error |= CPUERR_YELLOW
        return
    st.R[Reg.SP] = 4
    raise BusInit(f"red zone: kernel stack at octal {oct(sp)}",
                  request=TRAP_RED, cpu_error=CPUERR_RED)


def take_requested_trap(cpu: CPU) -> None:
    """Take the most important requested trap."""
    st = cpu.state
    for request, vector, clears in TRAP_TABLE:
        if st.trap_requests & request:
            st.trap_requests &= ~clears
            enter_vector(cpu, vector, limit_stack=request not in (TRAP_RED, TRAP_YEL))
            return


def enter_vector(cpu: CPU, vector: int, *, limit_stack: bool = True) -> None:
    """
    Common trap/interrupt entry (§5.5). The new PC and PSW come from kernel D
    space; the old PSW and PC go on the stack of the NEW mode (§5.1 "separate
    SP per mode"), and the new previous-mode field records the old mode.

    When the vector cannot be read the CPU halts. When the kernel stack cannot
    be written, the 11/70 and J-11 switch to an emergency stack at 4 and trap
    through 4; other machines halt.
    """
    st = cpu.state
    bus = _bus(cpu)
    st.waiting = False
    old_pc, old_psw = st.R[Reg.PC], st.psw.value
    bus.trap_entry(vector)
    try:
        new_pc = bus.read_word(vector, mode=KERNEL)
        new_psw = bus.read_word(vector + 2, mode=KERNEL)
    except BusInit:
        st.halted = True
        return
    banked = st.banked
    new_mode = new_psw >> 14 if banked else KERNEL
    sp = st.R[Reg.SP] if not banked or new_mode == st.mode else st.sps[new_mode]
    try:
        bus.write_word((sp - 2) & 0o177777, old_psw, mode=new_mode)
        bus.write_word((sp - 4) & 0o177777, old_pc, mode=new_mode)
    except BusInit as exc:
        if not cpu.profile.has_mmu:
            st.halted = True
            return
        cpu.abort(exc)
        if new_mode == KERNEL:
            st.trap_requests |= TRAP_RED
            st.cpu_error |= CPUERR_RED
            if st.mode == KERNEL:
                st.R[Reg.SP] = 4
            else:
                st.sps[KERNEL] = 4
        return
    if banked:
        new_psw = (new_psw & ~PSW.Prev_MODE) | st.mode << 12
    st.load_psw(new_psw)
    st.R[Reg.SP] = (sp - 4) & 0o177777
    st.R[Reg.PC] = new_pc
    if limit_stack:
        try:
            check_stack(cpu, st.R[Reg.SP])
        except BusInit as exc:
            cpu.abort(exc)
            return
    bus.trap_done()
