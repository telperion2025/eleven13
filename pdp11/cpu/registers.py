# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
CPU registers and Program Status Word (spec §5.1).

The PDP-11's register file is unusual: R6 is the stack pointer and R7 is
the program counter, both addressed like general registers. That means
address-mode calculations run with the SAME hardware for data operands
and for PC-relative code — the core decoder depends on this symmetry.
"""

from __future__ import annotations

from array import array
from enum import IntEnum

from pdp11.cpu.fp11 import FP11


class Reg(IntEnum):
    """Register indices; R6=SP and R7=PC per the PDP-11 Processor Handbook."""
    R0 = 0
    R1 = 1
    R2 = 2
    R3 = 3
    R4 = 4
    R5 = 5
    SP = 6   # a.k.a. R6: stack pointer (per-mode stacks on 11/70 & 11/94 only)
    PC = 7   # a.k.a. R7: program counter — also usable as an index register


class PSW:
    """
    The Program Status Word at octal 177776, low byte at 177777.

    Layout (16 bits):
        bit 15..14  current mode (00=kernel, 01=supervisor, 11=user)
        bit 13..12  previous mode        (kernel-only machines: hard 0)
        bit 11      register set (11/70 and J-11)
        bit  8      CIS instruction suspended (J-11)
        bit  7..5   priority level (IPL 0-7)        — internal copies
        bit  4      T (trace trap after each instruction)
        bit  3      N (negative)
        bit  2      Z (zero)
        bit  1      V (overflow)
        bit  0      C (carry)
    The 11/20 has no mode bits: those read as 0 and writes are ignored.
    """

    # bit masks — octal literals per §10.1 of the spec
    N = 0o000010
    Z = 0o000004
    V = 0o000002
    C = 0o000001
    T = 0o000020
    IPL_MASK = 0o000340  # bits 7..5
    RS = 0o004000        # bit 11: register set (11/70 and J-11)
    Curr_MODE = 0o140000  # bits 15..14
    Prev_MODE = 0o030000  # bits 13..12

    def __init__(self) -> None:
        self._value: int = 0         # raw 16-bit storage, one word, like real HW

    @property
    def value(self) -> int:
        """Raw PSW word, readable as if via MFPS (1177776 on MMU machines)."""
        return self._value

    @value.setter
    def value(self, v: int) -> None:
        """Set the whole PSW (used by RTI/RTT/MTPS — trap handler return)."""
        self._value = v & 0o177777

    # -- individual condition-code read/write (most-used ops) ------------
    def get(self, mask: int) -> bool:
        """Test one condition bit — e.g. psw.get(PSW.N) reads the N flag."""
        return bool(self._value & mask)

    def set(self, mask: int, on: bool) -> None:
        """Set/clear one or more bits, used by every instruction's post-ops."""
        if on:
            self._value |= mask
        else:
            self._value &= ~mask

    @property
    def ipl(self) -> int:
        """Current interrupt priority level 0-7; interrupt mask for §5.5."""
        return (self._value & PSW.IPL_MASK) >> 5


STACK_YELLOW = 0o400        # kernel stack limit when no stack limit register is set
STACK_RED = 0o340


class CPUState:
    """Complete architectural state — the exact contents of a snapshot
    (excluding caches/per-quantum scratch). One field, one hardware
    register; nothing else gets to hide in here (§15 requirement).

    On MMU machines (11/70, 11/94) R6 is banked per mode and R0-R5 come in two
    sets selected by PSW <11>. `R` always holds the registers in use; `sps` and
    `other_set` hold the ones that are not. Every PSW change that can affect
    the modes or the register set goes through load_psw()."""

    def __init__(self, banked: bool = False, psw_mask: int = 0o177777) -> None:
        # 8 general registers, 16-bit each (R0..R5, SP, PC)
        self.R: array[int] = array("H", [0] * 8)
        self.psw = PSW()
        self.psw_mask = psw_mask     # PSW bits this machine implements
        self.halted: bool = False    # HALT reached: drop to ODT (§9)
        self.waiting: bool = False   # WAIT reached: park CPU until interrupt (§5.5)
        self.banked = banked         # profile.has_mmu: per-mode SP banks active
        self.sps: array[int] = array("H", [0] * 4)   # per-mode SP (index = mode)
        self.other_set: array[int] = array("H", [0] * 6)  # R0-R5 of the unselected set
        self.fp = FP11()             # FP11 accumulators/FPS (§5.1; FPU machines only)
        self.trap_requests = 0       # cpu/trap_requests.py bits, taken by CPU.step
        self.cpu_error = 0           # CPU error register (177766)
        self.stack_limit = 0         # stack limit register (177774)
        self.pirq = 0                # program interrupt request register (177772)
        # What memory management needs to restart an instruction (MMR1, MMR2).
        self.register_changes = 0
        self.instruction_pc = 0

    @property
    def mode(self) -> int:
        """Current processor mode: 0 kernel, 1 supervisor, 3 user."""
        return self.psw.value >> 14

    def load_psw(self, value: int, *, protected: bool = False) -> None:
        """Load the whole PSW, switching stack pointer and register set to
        match. `protected` is how RTI and RTT load it outside kernel mode: the
        priority is kept, and modes and register set can only gain bits."""
        old = self.psw.value
        value &= self.psw_mask
        if protected:
            keep = PSW.Curr_MODE | PSW.Prev_MODE | PSW.RS
            value = (value & ~PSW.IPL_MASK) | (old & (keep | PSW.IPL_MASK))
        self.psw.value = value
        if not self.banked:
            return
        self.switch_mode(value >> 14, old >> 14)
        if (old ^ value) & PSW.RS:
            for i in range(6):
                self.R[i], self.other_set[i] = self.other_set[i], self.R[i]

    def switch_mode(self, new_cm: int, old_cm: int | None = None) -> None:
        """Swap R6 with the SP bank of the new current mode (§5.1, 11/70/94).
        No-op on non-banked (flat) machines."""
        if not self.banked:
            return
        if old_cm is None:
            old_cm = self.mode
        if new_cm == old_cm:
            return
        self.sps[old_cm] = self.R[Reg.SP]
        self.R[Reg.SP] = self.sps[new_cm]

    def note_register_change(self, reg: int, delta: int) -> None:
        """Record an autoincrement or autodecrement for MMR1."""
        change = (delta & 0o37) << 3 | reg
        changes = self.register_changes
        self.register_changes = change << 8 | changes if changes else change
