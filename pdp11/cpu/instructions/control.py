# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
Control instructions (spec §3 layout; Processor Handbook group 0):
HALT 0o000000, WAIT 0o000001, RTI 0o000002, BPT 0o000003, IOT 0o000004,
RESET 0o000005, RTT 0o000006, the condition-code operators 0o000240-0o000277
(NOP = 0o000240), plus MTPS 0o1064dd / MFPS 0o1067dd on the machines that have them.

RTI/RTT pop the saved PC then PSW (reverse of the trap push order, §5.5).
BPT traps through 000014 (shared with the T-bit on the 11/20), IOT through
000020. RESET asserts bus init: every attached device's reset() runs (§6.1);
on the 11/20 the PSW itself is not modified. HALT parks the CPU (halted flag);
the ODT console takes over in M2 (§9). WAIT parks until an interrupt (§5.5).
"""

from __future__ import annotations

from pdp11.cpu import traps
from pdp11.cpu.core import CPU, opcode, read_op, resolve_operand, write_op
from pdp11.cpu.registers import PSW, Reg
from pdp11.cpu.trap_requests import CPUERR_HALT, TRAP_BPT, TRAP_IOT, TRAP_PRV, TRAP_TRC

USER = 3


@opcode(0o000000, fmt="none")
def instr_HALT(cpu: CPU) -> None:
    """HALT: stop the CPU; on real hardware control falls to the console
    (ODT, §9 — wired up in M2). Outside kernel mode it
    traps through 4 instead."""
    st = cpu.state
    if st.mode == 0:
        st.halted = True
    else:
        st.cpu_error |= CPUERR_HALT
        traps.trap(cpu, TRAP_PRV)


@opcode(0o000001, fmt="none")
def instr_WAIT(cpu: CPU) -> None:
    """WAIT: park the CPU until an interrupt outranks the PSW IPL (§5.5);
    interrupts.service() in CPU.step wakes it."""
    cpu.state.waiting = True


@opcode(0o000002, fmt="none")
def instr_RTI(cpu: CPU) -> None:
    """RTI: PC <- (SP)+, PSW <- (SP)+ — return from trap/interrupt. Outside
    kernel mode the priority cannot change and the mode fields can only be
    raised. A T bit it restores traces at once; the 11/20 waits for the next
    instruction."""
    _return_from_trap(cpu)
    if cpu.profile.has_rtt and cpu.state.psw.value & PSW.T:
        traps.trap(cpu, TRAP_TRC)


def _return_from_trap(cpu: CPU) -> None:
    st = cpu.state
    bus = cpu.bus
    assert bus is not None
    sp = st.R[Reg.SP]
    new_pc = bus.read_word(sp)
    new_psw = bus.read_word((sp + 2) & 0o177777)
    st.R[Reg.SP] = (sp + 4) & 0o177777
    st.load_psw(new_psw, protected=st.mode != 0)
    st.R[Reg.PC] = new_pc


@opcode(0o000003, fmt="none")
def instr_BPT(cpu: CPU) -> None:
    """BPT: breakpoint trap through vector 000014 (shared with T-bit)."""
    traps.trap(cpu, TRAP_BPT)


@opcode(0o000004, fmt="none")
def instr_IOT(cpu: CPU) -> None:
    """IOT: I/O trap through vector 000020 (§5.5)."""
    traps.trap(cpu, TRAP_IOT)


@opcode(0o000005, fmt="none")
def instr_RESET(cpu: CPU) -> None:
    """RESET: bus init — reset every attached device (§6.1); the PSW is
    unchanged on the 11/20. A no-op outside kernel mode. The ~10 ms bus-init
    delay is modeled by the bus layer's cycle accounting in M2+ (§5.6), not
    by a wall clock."""
    if cpu.state.mode:
        return
    assert cpu.bus is not None
    cpu.bus.reset_cpu_registers()
    for dev in cpu.devices:
        cpu.clock.cancel_owned_by(dev)            # abort whatever it had in flight
        dev.int_acked = frozenset()
        dev.reset()


@opcode(0o000006, caps="EIS", fmt="none")
def instr_RTT(cpu: CPU) -> None:
    """RTT: like RTI, but a T bit it restores takes effect only after the
    next instruction. Not on the 11/20."""
    _return_from_trap(cpu)


@opcode(0o000007, fmt="none")
def instr_MFPT(cpu: CPU) -> None:
    """MFPT: R0 <- processor type (5 on the J-11). Reserved on older CPUs."""
    if cpu.profile.cpu_type is None:
        traps.reserved_instruction(cpu)
    else:
        cpu.state.R[0] = cpu.profile.cpu_type


@opcode(0o000240, mask=0o177740, fmt="none")      # 0o000240-0o000277: NOP + condition codes
def instr_COND(cpu: CPU) -> None:
    """
    Condition-code operators. Bits 3-0 of the low byte select N/Z/V/C;
    bit 4 selects set (1) vs clear (0). 0o000240 is NOP (no flag bits).
    Processor Handbook, condition code instruction table.
    """
    word = cpu.last_op_word
    flags = word & 0o17                           # 0o01=C 0o02=V 0o04=Z 0o10=N
    if flags == 0:                                # NOP (0o000240)
        return
    set_op = bool(word & 0o20)                    # 0o00024x/25x clear, 0o00026x/27x set
    cpu.state.psw.set(flags, set_op)


@opcode(0o000230, mask=0o177770, caps="MMU", fmt="none")    # SPL 0o00023m (11/45+)
def instr_SPL(cpu: CPU) -> None:
    """SPL m: set interrupt priority level — PSW<7:5> <- m (Lions' commentary:
    "spl set IPL to m 00023m"). A no-op outside kernel mode."""
    psw = cpu.state.psw
    if psw.value & PSW.Curr_MODE:
        return                                    # kernel mode only
    psw.value = (psw.value & ~PSW.IPL_MASK) | ((cpu.last_op_word & 0o7) << 5)


@opcode(0o106400, mask=0o177700, caps="MPS", fmt="dst")   # MTPS 0o1064dd
def instr_MTPS(cpu: CPU) -> None:
    """MTPS dd: move BYTE to PSW — PSW<7:0> <- src<7:0>. The T bit cannot be
    changed this way, and outside kernel mode only the condition codes are
    written. LSI-11 and J-11 only."""
    st = cpu.state
    bus = cpu.bus
    assert bus is not None
    spec = cpu.last_op_word & 0o77
    ea = resolve_operand(st, bus, spec, True)
    val = read_op(cpu, spec, ea, True)
    psw = st.psw
    writable = 0o17 if psw.value & PSW.Curr_MODE else 0o357
    psw.value = (psw.value & ~writable) | (val & writable)


@opcode(0o106700, mask=0o177700, caps="MPS", fmt="dst")   # MFPS 0o1067dd
def instr_MFPS(cpu: CPU) -> None:
    """MFPS dd: move BYTE from PSW — dst<7:0> <- PSW<7:0>, sign-extended
    when dst is a register. N Z from the byte, V = 0. LSI-11 and J-11 only."""
    st = cpu.state
    bus = cpu.bus
    assert bus is not None
    spec = cpu.last_op_word & 0o77
    ea = resolve_operand(st, bus, spec, True)
    val = st.psw.value & 0o377
    st.psw.set(PSW.N, bool(val & 0o200))
    st.psw.set(PSW.Z, val == 0)
    st.psw.set(PSW.V, False)
    if ea < 0:
        st.R[spec & 0o7] = val | (0o177400 if val & 0o200 else 0)
    else:
        write_op(cpu, spec, ea, val, True)


@opcode(0o006400, mask=0o177700, caps="EIS", fmt="none")  # MARK 0o0064nn
def instr_MARK_SPL(cpu: CPU) -> None:
    """MARK nn (0o0064nn): SP <- PC + 2*nn ; PC <- R5 ; R5 <- (SP)+ — the
    caller's MARK frame is executed on the stack by the return routine
    (Lions' PDP-11 commentary). Not on the 11/20."""
    st = cpu.state
    n = cpu.last_op_word & 0o77
    assert cpu.bus is not None
    frame = (st.R[Reg.PC] + 2 * n) & 0o177777
    st.R[Reg.PC] = st.R[5]
    st.R[5] = cpu.bus.read_word(frame)
    st.R[Reg.SP] = (frame + 2) & 0o177777


def _prev_mode(cpu: CPU) -> int:
    """The PSW previous-mode field <13:12> (11/70/94, §5.1)."""
    return (cpu.state.psw.value & PSW.Prev_MODE) >> 12


def _set_nz(cpu: CPU, val: int) -> None:
    """MFPx/MTPx condition codes: N Z from the word moved, V = 0."""
    psw = cpu.state.psw
    psw.set(PSW.N, bool(val & 0o100000))
    psw.set(PSW.Z, val == 0)
    psw.set(PSW.V, False)


def _move_from_prev(cpu: CPU, is_instruction: bool) -> None:
    """MFPI/MFPD core: read a word from the PREVIOUS mode's I or D space and
    push it on the current stack (§5.7). Mode 0 with SP reads the previous
    mode's stack pointer."""
    st = cpu.state
    bus = cpu.bus
    assert bus is not None
    spec = cpu.last_op_word & 0o77
    prev = _prev_mode(cpu)
    ea = resolve_operand(st, bus, spec)
    if ea >= 0:
        # When both modes are user, MFPI reads D space: a program cannot read the
        # text of an execute-only page.
        i_space = is_instruction and not prev == st.mode == USER
        val = bus.read_word(ea, fetch=i_space, mode=prev)
    elif spec == Reg.SP and prev != st.mode:
        val = st.sps[prev]
    else:
        val = st.R[spec]
    _set_nz(cpu, val)
    traps.push_word(cpu, val)


def _move_to_prev(cpu: CPU, is_instruction: bool) -> None:
    """MTPI/MTPD core: pop a word off the current stack and write it to the
    PREVIOUS mode's I or D space (§5.7). The pop happens before the
    destination address is evaluated."""
    st = cpu.state
    bus = cpu.bus
    assert bus is not None
    spec = cpu.last_op_word & 0o77
    prev = _prev_mode(cpu)
    val = traps.pop_word(cpu)
    st.register_changes = 2 << 3 | Reg.SP             # MMR1 records this pop
    _set_nz(cpu, val)
    ea = resolve_operand(st, bus, spec)
    if ea >= 0:
        bus.write_word(ea, val, fetch=is_instruction, mode=prev)
    elif spec == Reg.SP and prev != st.mode:
        st.sps[prev] = val
    else:
        st.R[spec] = val


@opcode(0o006500, mask=0o177700, caps="MMU", fmt="dst")   # MFPI 0o0065ss
def instr_MFPI(cpu: CPU) -> None:
    """MFPI ss: -(SP) <- previous mode's I space (§5.7)."""
    _move_from_prev(cpu, is_instruction=True)


@opcode(0o006600, mask=0o177700, caps="MMU", fmt="dst")   # MTPI 0o0066dd
def instr_MTPI(cpu: CPU) -> None:
    """MTPI dd: previous mode's I space <- (SP)+ (§5.7)."""
    _move_to_prev(cpu, is_instruction=True)


@opcode(0o106500, mask=0o177700, caps="MMU", fmt="dst")   # MFPD 0o1065ss
def instr_MFPD(cpu: CPU) -> None:
    """MFPD ss: -(SP) <- previous mode's D space (§5.7)."""
    _move_from_prev(cpu, is_instruction=False)


@opcode(0o106600, mask=0o177700, caps="MMU", fmt="dst")   # MTPD 0o1066dd
def instr_MTPD(cpu: CPU) -> None:
    """MTPD dd: previous mode's D space <- (SP)+ (§5.7)."""
    _move_to_prev(cpu, is_instruction=False)
