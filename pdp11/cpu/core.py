# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
CPU core: fetch, decode, execute loop. M1 scope: 11/20 BASE instructions
over flat memory only (§12 milestone M1) — no MMU, no EIS, byte and word
modes complete on the single- and double-operand groups.

Every instruction has a per-machine cycle COST used to advance the
SystemClock (§5.6). Costs follow the 11/20 column of the Processor
Handbook timing tables; the 11/03/70/94 columns arrive in M4-M6.

Dispatch design (§5.3, §14): the @opcode decorator registers handlers in a
module-level registry; CPU.__init__ renders it into per-nibble buckets
(op_word >> 12) so the fetch path is a dict lookup plus a short masked scan
— a prebuilt table beats method resolution in the hot loop. Group 0o0xxx
(control, single-operand, branches, JSR/RTS, EIS) is the large secondary
bucket decoded by masked patterns, exactly the hardware's two-level decode.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from typing import NamedTuple, Protocol

from pdp11.bus.abstract_bus import BusDevice, BusInit
from pdp11.config.profiles import CpuCap, MachineProfile
from pdp11.cpu import interrupts, traps
from pdp11.cpu.registers import PSW, STACK_YELLOW, CPUState, Reg
from pdp11.cpu.trap_requests import TRAP_TRC
from pdp11.errors import EmulationError
from pdp11.system_clock import SystemClock

# Operand-specifier bit fields (§5.2) — octal literals per §10.1.
DEC_ADDR_MODE = 0o70  # mask covering mode bits <5:3> of an operand specifier
DEC_REG_NUM = 0o07    # mask covering register bits <2:0> of an operand specifier

WORD_MASK = 0o177777  # PDP-11 arithmetic is always modulo 0o200000 (16-bit)
BYTE_MASK = 0o377
SIGN_BIT = 0o100000   # bit 15: the sign of a 16-bit word

# Per-instruction BASE bus-cycle cost keyed by opcode group (op_word >> 12),
# per §17.10 step 6 — filled at implementation time, never retrofitted.
# Values: PDP-11/20 column of the Processor Handbook timing table expressed
# in bus cycles (1 Unibus cycle ≈ 150 ns); each operand memory transfer is
# counted separately by the bus (one cycle per word/byte transfer), so these
# are the CPU-side base costs only. Refine against SIMH traces per §22.4.
COSTS: dict[int, int] = {
    0o00: 0o3,  # group 0: control, condition codes, branches, single-operand, JSR/RTS
    0o01: 0o3, 0o11: 0o3,   # MOV / MOVB
    0o02: 0o3, 0o12: 0o3,   # CMP / CMPB
    0o03: 0o3, 0o13: 0o3,   # BIT / BITB
    0o04: 0o3, 0o14: 0o3,   # BIC / BICB
    0o05: 0o3, 0o15: 0o3,   # BIS / BISB
    0o06: 0o3,              # ADD (word only on the 11/20)
    0o07: 0o5,              # EIS group 0o07xxxx (capability-gated, §5.4)
    0o10: 0o3,              # byte single-operand group + hi branches + EMT/TRAP
    0o16: 0o3,              # SUB (word only)
    0o17: 0o5,              # FP11 group 0o17xxxx (capability-gated, §5.8)
}


class MemoryInterface(Protocol):
    """The single memory/I/O face the CPU talks to (§4.2). Flat 16-bit mode
    in M1 (SystemBoard); MMU-mapped 22-bit mode is selected here in M5/M6.
    On MMU machines addresses are 16-bit virtual: `fetch=True` selects
    I-space (instruction fetches never touch the D-space map, §5.7) and
    `mode` overrides the PSW current mode (MFPI/MTPI previous-space).
    `modify` marks a read whose operand the instruction then writes."""

    cycles_used: int  # bus transfers since begin_instruction() — the operand cost

    def begin_instruction(self) -> None: ...
    def read_word(self, addr: int, *, fetch: bool = False, mode: int | None = None,
                  modify: bool = False) -> int: ...
    def write_word(self, addr: int, value: int, *, fetch: bool = False,
                   mode: int | None = None) -> None: ...
    def read_byte(self, addr: int, *, fetch: bool = False, mode: int | None = None,
                  modify: bool = False) -> int: ...
    def write_byte(self, addr: int, value: int, *, fetch: bool = False,
                   mode: int | None = None) -> None: ...
    def poll_interrupt(self) -> tuple[int, int] | None:
        """Bus arbitration result (vector, ipl) or None — the CPU asks the
        BUS, never the devices directly (§6.1)."""
        ...
    def acknowledge_interrupt(self, vector: int) -> None:
        """Tell the bus that the CPU took the interrupt it last granted."""
        ...
    def check_stack(self, sp: int) -> None:
        """SP was decremented: apply the kernel stack limit (cpu/traps.py)."""
        ...
    def reset_cpu_registers(self) -> None:
        """RESET: memory management off, PIRQ and stack limit cleared."""
        ...
    def trap_entry(self, vector: int) -> None:
        """The CPU starts taking a trap or interrupt."""
        ...
    def trap_done(self) -> None:
        """The CPU finished taking it."""
        ...
    def service_dma(self) -> int:
        """NPR cycle stealing at word granularity (§5.5/§6.1): returns the
        number of bus cycles stolen from the CPU by DMA this instruction."""
        ...


Handler = Callable[["CPU"], None]


class OpEntry(NamedTuple):
    """One registered opcode: masked pattern, handler, capability tag, and
    the operand format (documentation for the disassembler and tests)."""
    mask: int
    pattern: int
    fn: Handler
    caps: str   # CpuCap name: BASE / EIS / CIS / FPU / MMU (§5.4)
    fmt: str    # operand format: none | dst | src | src_dst | branch | jsr | rts
    name: str


_REGISTRY: list[OpEntry] = []


def opcode(number: int, caps: str = "BASE", mask: int = 0o177777,
           fmt: str = "none") -> Callable[[Handler], Handler]:
    """
    Decorator: declare a function as the handler for octal opcode `number`
    (matched as op_word & mask == number). The dispatcher renders the
    registry into jump buckets at __init__ time — per §14 (performance):
    a prebuilt table beats method resolution in the fetch path.
    """
    def register(fn: Handler) -> Handler:
        _REGISTRY.append(
            OpEntry(mask & WORD_MASK, number & mask & WORD_MASK, fn, caps, fmt, fn.__name__))
        return fn
    return register


# Operand specifiers (R7), (R7)+ and -(R7): the operand is part of the instruction
# stream, so split I/D machines take it from I space (§5.7).
PC_OPERANDS = frozenset((0o17, 0o27, 0o47))


def resolve_operand(state: CPUState, bus: MemoryInterface, spec: int, is_byte: bool = False) -> int:
    """
    Evaluate an operand's effective address, applying auto-increment/
    decrement, indexing, and indirection relative to Rn or PC (§5.2).
    The PDP-11 has no separate load/store instructions: every instruction
    embeds its addressing scheme in the operand specifier itself.

    Returns the effective byte address for modes 1-7, or -1 for mode 0
    (register direct — the caller reads/writes Rn itself). Side effects
    (register auto-inc/dec) happen here, exactly once per operand specifier,
    and are recorded so that an aborted instruction can be restarted (MMR1).
    """
    mode = (spec & DEC_ADDR_MODE) >> 3
    reg = spec & DEC_REG_NUM
    if mode == 0:
        return -1                                     # operand is in Rn itself
    regs = state.R
    if mode == 1:                                     # (Rn) register-deferred
        return regs[reg]
    if mode < 4:                                      # (Rn)+ and @(Rn)+
        addr = regs[reg]
        # a byte operand steps by 1 — EXCEPT through SP and PC, which always
        # stay word aligned (mode 2 with R7 is the immediate constant, §5.2)
        step = 1 if is_byte and mode == 2 and reg < Reg.SP else 2
        regs[reg] = (addr + step) & WORD_MASK
        state.note_register_change(reg, step)
        return addr if mode == 2 else bus.read_word(addr, fetch=reg == Reg.PC)
    if mode < 6:                                      # -(Rn) and @-(Rn)
        step = 1 if is_byte and mode == 4 and reg < Reg.SP else 2
        addr = (regs[reg] - step) & WORD_MASK
        regs[reg] = addr
        state.note_register_change(reg, -step)
        if reg == Reg.SP and addr < STACK_YELLOW + state.stack_limit:
            bus.check_stack(addr)
        return addr if mode == 4 else bus.read_word(addr, fetch=reg == Reg.PC)
    # X(Rn) and @X(Rn): the index word is part of the instruction stream
    pc = regs[Reg.PC]
    index = bus.read_word(pc, fetch=True)
    regs[Reg.PC] = (pc + 2) & WORD_MASK
    addr = (regs[reg] + index) & WORD_MASK            # PC: relative address (§5.2)
    return addr if mode == 6 else bus.read_word(addr)


def read_op(cpu: CPU, spec: int, ea: int, is_byte: bool, modify: bool = False) -> int:
    """Read an operand whose EA was produced by resolve_operand (ea == -1
    means mode 0, register direct; byte ops use the register's low byte).
    `modify` says that the instruction goes on to write the same operand, so
    the MMU checks for write access before the read."""
    bus = cpu.bus
    if bus is None:
        raise EmulationError("read_op with no bus attached")
    if ea < 0:
        value = cpu.state.R[spec & DEC_REG_NUM]
        return value & BYTE_MASK if is_byte else value
    fetch = spec in PC_OPERANDS
    if is_byte:
        return bus.read_byte(ea, fetch=fetch, modify=modify)
    return bus.read_word(ea, fetch=fetch, modify=modify)


def write_op(cpu: CPU, spec: int, ea: int, value: int, is_byte: bool) -> None:
    """Write an operand result back through its (already resolved) EA;
    mode 0 writes the register, byte mode only replaces the low byte."""
    bus = cpu.bus
    if bus is None:
        raise EmulationError("write_op with no bus attached")
    if ea < 0:
        reg = spec & DEC_REG_NUM
        if is_byte:
            cpu.state.R[reg] = (cpu.state.R[reg] & 0o177400) | (value & BYTE_MASK)  # keep bits 15-8
        else:
            cpu.state.R[reg] = value & WORD_MASK
    elif is_byte:
        bus.write_byte(ea, value, fetch=spec in PC_OPERANDS)
    else:
        bus.write_word(ea, value, fetch=spec in PC_OPERANDS)


class CPU:
    """PDP-11 processor, machine-independent; behavior is parameterized
    entirely by the MachineProfile + functions on memory/io_bus."""

    def __init__(self, profile: MachineProfile, clock: SystemClock) -> None:
        import pdp11.cpu.instructions  # noqa: F401 — importing registers every handler
        self.profile = profile
        self.clock = clock                  # deterministic scheduler (§5.6)
        self.state = CPUState(banked=profile.has_mmu, psw_mask=profile.psw_mask)
        self.bus: MemoryInterface | None = None   # injected by the board (§4.2)
        self.devices: list[BusDevice] = []           # injected: bus-ordered device list
        self.last_op_word: int = 0                   # opcode of the current/last instruction
        self.last_instr_addr: int = 0                # its address (FP-exception FEA, §5.8)
        # ring of the last 8 dispatched opcodes — the §18.3 crash dump prints these
        self.op_trace: deque[int] = deque(maxlen=8)
        # dispatch buckets: opcode nibble -> masked entries, most specific first
        buckets: dict[int, list[OpEntry]] = {}
        for entry in _REGISTRY:
            # entries whose mask frees bit 15 (word/byte op pairs) live in the
            # bits-14-12 bucket so e.g. MOVB (nibble 0o11) finds MOV (nibble 0o01)
            key = entry.pattern >> 12 if entry.mask & 0o100000 else (entry.pattern >> 12) & 0o7
            buckets.setdefault(key, []).append(entry)
        for entries in buckets.values():
            entries.sort(key=lambda e: -bin(e.mask).count("1"))
        self._dispatch: dict[int, list[OpEntry]] = buckets
        self._handlers: dict[int, Handler] = {}      # opcode word -> handler, filled on use

    def _lookup(self, op_word: int) -> OpEntry | None:
        """Two-level decode: nibble bucket (§5.3), then masked patterns.
        Falls back to the bits-14-12 bucket for word/byte opcode pairs."""
        nib = op_word >> 12
        for entry in self._dispatch.get(nib, ()):
            if op_word & entry.mask == entry.pattern:
                return entry
        alt = nib & 0o7
        if alt != nib:
            for entry in self._dispatch.get(alt, ()):
                if op_word & entry.mask == entry.pattern:
                    return entry
        return None

    # -- hot path (everything below is per-instruction, no allocations) --
    def step(self) -> None:
        """
        Execute exactly one instruction — the unit of granularity for
        single-step debugging and for the §11 acceptance tests.
        """
        st = self.state
        if self.bus is None:
            raise EmulationError("CPU has no bus: the board must inject MemoryInterface")
        bus = self.bus
        bus.begin_instruction()
        if st.halted:
            return                            # parked: ODT owns the machine (§9)
        # NPR cycle stealing FIRST — it outranks BR (§6.1). The stolen cycles
        # are the DMA words' bus transfers, already counted in cycles_used.
        bus.service_dma()
        if st.trap_requests:                  # left over from the last instruction
            traps.take_requested_trap(self)
            cost = COSTS[0o00] + bus.cycles_used
        elif interrupts.service(self, bus.poll_interrupt()):   # then the BR grant
            # interrupt taken between instructions (§5.5): vector fetch cost only
            cost = COSTS[0o00] + bus.cycles_used
        elif st.waiting:
            # WAIT: park until an interrupt outranks the PSW IPL (§5.5); the
            # clock still advances one cycle so scheduled events can fire.
            if st.psw.value & PSW.T:
                st.trap_requests |= TRAP_TRC
            cost = 1 + bus.cycles_used
        else:
            pc = st.R[Reg.PC]
            self.last_instr_addr = pc
            st.instruction_pc = pc
            st.register_changes = 0
            trace = st.psw.value & PSW.T      # T set when the instruction starts
            op_word = 0
            try:
                op_word = bus.read_word(pc, fetch=True)
                st.R[Reg.PC] = (pc + 2) & WORD_MASK
                self.last_op_word = op_word   # handlers decode byte/group from it
                self.op_trace.append(op_word)  # §18.3 crash-dump trace
                handler = self._handlers.get(op_word)
                if handler is None:
                    handler = self._decode(op_word)
                handler(self)
            except BusInit as exc:
                self.abort(exc)
            if trace:
                st.trap_requests |= TRAP_TRC
            if st.trap_requests:
                traps.take_requested_trap(self)
            cost = COSTS.get(op_word >> 12, COSTS[0o00]) + bus.cycles_used
        for event in self.clock.advance(cost):         # drain due device events (§5.6)
            event()

    def abort(self, exc: BusInit) -> None:
        """An access failed (§5.5): the instruction stops where it is, and the
        matching trap follows."""
        self.state.trap_requests |= exc.request
        self.state.cpu_error |= exc.cpu_error

    def _decode(self, op_word: int) -> Handler:
        """The handler for an opcode on this machine, remembered for next time.
        Unknown opcodes and options that are not fitted are reserved (§5.4)."""
        entry = self._lookup(op_word)
        if entry is None or (entry.caps != "BASE" and not self.profile.has(CpuCap[entry.caps])):
            handler: Handler = traps.reserved_instruction
        else:
            handler = entry.fn
        self._handlers[op_word] = handler
        return handler

    def power_fail_trap(self) -> None:
        """The --powerfail/--powerrestore injection event (§5.5): a bound
        method so the scheduler queue stays serializable for snapshots (§15)
        — scheduled via clock.schedule(cycles, cpu.power_fail_trap)."""
        traps.power_fail(self)
