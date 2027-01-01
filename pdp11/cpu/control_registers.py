# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
CPU control registers in the I/O page: the 11/70 and J-11 block at 177740-177775
(memory error, cache control, memory size, CPU error, program interrupt request,
stack limit) and the console switch/display register at 177570.

Operating systems read these to find out which CPU they run on, how much memory
it has, and what caused a trap through 4. There is no cache here, so the cache
registers only remember what was written to them. Behaviour follows SIMH
pdp11_cpumod.c (CPU70_rd/wr, CPUJ_rd/wr).

The PSW at 177776 is a window of its own (board.py).
"""

from __future__ import annotations

from typing import Any

from pdp11.bus.abstract_bus import BusDevice, BusInit
from pdp11.cpu.registers import CPUState
from pdp11.cpu.trap_requests import CPUERR_IO_TIMEOUT

CPU_REGISTERS_BASE = 0o177740
SWITCH_REGISTER_BASE = 0o177570

# Offsets from 177740
LOW_ERROR, HIGH_ERROR, MEMORY_ERROR, CACHE_CONTROL = 0o00, 0o02, 0o04, 0o06
MAINTENANCE, HIT_MISS = 0o10, 0o12
LOWER_SIZE, UPPER_SIZE, SYSTEM_ID, CPU_ERROR = 0o20, 0o22, 0o24, 0o26
MICRO_BREAK, PIRQ, STACK_LIMIT = 0o30, 0o32, 0o34

KB11_REGISTERS = (LOW_ERROR, HIGH_ERROR, MEMORY_ERROR, CACHE_CONTROL, MAINTENANCE, HIT_MISS,
                  LOWER_SIZE, UPPER_SIZE, SYSTEM_ID, CPU_ERROR, MICRO_BREAK, PIRQ, STACK_LIMIT)
J11_REGISTERS = (MEMORY_ERROR, CACHE_CONTROL, MAINTENANCE, HIT_MISS, CPU_ERROR, PIRQ)

SYSTEM_ID_VALUE = 0o011064        # any serial number will do; this is SIMH's
J11_HIT_MISS = 0o10               # RT-11 and RSX expect a non-zero hit/miss register


def encode_pirq(value: int) -> int:
    """PIRQ contents after a write: request bits <15:9>, plus the number of the
    highest one in both <7:5> and <3:1>."""
    requests = value & 0o177000
    level = (requests >> 9).bit_length()
    return requests | level << 5 | level << 1


class CPURegisters(BusDevice):
    """The register block at 177740."""

    window_size = 0o36
    name = "CPU"

    def __init__(self, state: CPUState, memory_bytes: int, *, is_j11: bool) -> None:
        self._state = state
        self._memory_blocks = memory_bytes >> 6
        self._is_j11 = is_j11
        self._present = J11_REGISTERS if is_j11 else KB11_REGISTERS
        self._cache_control = 0
        self._micro_break = 0

    def _check(self, reg: int) -> None:
        if reg not in self._present:
            raise BusInit(f"no CPU register at octal {oct(CPU_REGISTERS_BASE + reg)}",
                          cpu_error=CPUERR_IO_TIMEOUT)

    def read_word(self, offset: int) -> int:
        self._check(offset)
        st = self._state
        if offset == HIT_MISS:
            return J11_HIT_MISS if self._is_j11 else 0
        return {
            CACHE_CONTROL: self._cache_control,
            LOWER_SIZE: self._memory_blocks - 1,
            SYSTEM_ID: SYSTEM_ID_VALUE,
            CPU_ERROR: st.cpu_error,
            MICRO_BREAK: self._micro_break,
            PIRQ: st.pirq,
            STACK_LIMIT: st.stack_limit,
        }.get(offset, 0)

    def write_word(self, offset: int, value: int) -> None:
        self._check(offset)
        st = self._state
        if offset == CACHE_CONTROL:
            self._cache_control = value
        elif offset == CPU_ERROR:
            st.cpu_error = 0                     # any write clears it
        elif offset == MICRO_BREAK:
            self._micro_break = value & 0o377
        elif offset == PIRQ:
            st.pirq = encode_pirq(value)
        elif offset == STACK_LIMIT:
            st.stack_limit = value & 0o177400

    def read_byte(self, offset: int) -> int:
        word = self.read_word(offset & ~1)
        return word >> 8 if offset & 1 else word & 0o377

    def write_byte(self, offset: int, value: int) -> None:
        reg = offset & ~1
        if not offset & 1:
            keep = self._cache_control & 0o177400 if reg == CACHE_CONTROL else 0
            self.write_word(reg, keep | value)
        elif reg == CACHE_CONTROL:
            self.write_word(reg, (self._cache_control & 0o377) | value << 8)
        elif reg in (PIRQ, STACK_LIMIT, MEMORY_ERROR, CPU_ERROR):
            self.write_word(reg, value << 8)
        else:
            self._check(reg)

    def reset(self) -> None:
        self._state.pirq = 0
        self._state.stack_limit = 0

    def serialize(self) -> dict[str, Any]:
        """PIRQ, stack limit and CPU error are saved with the CPU state."""
        return {"cache_control": self._cache_control, "micro_break": self._micro_break}

    def deserialize(self, state: dict[str, Any]) -> None:
        for key in ("cache_control", "micro_break"):
            if key not in state:
                raise ValueError(f"CPU register snapshot missing {key!r}")
        self._cache_control = state["cache_control"]
        self._micro_break = state["micro_break"]


class SwitchRegister(BusDevice):
    """Console switches (read) and display lights (write), one address."""

    window_size = 2
    name = "SWITCHES"

    def __init__(self) -> None:
        self.switches = 0
        self.display = 0

    def read_word(self, offset: int) -> int:
        return self.switches

    def write_word(self, offset: int, value: int) -> None:
        self.display = value

    def read_byte(self, offset: int) -> int:
        return self.switches >> 8 if offset & 1 else self.switches & 0o377

    def write_byte(self, offset: int, value: int) -> None:
        if offset & 1:
            self.display = (self.display & 0o377) | value << 8
        else:
            self.display = (self.display & 0o177400) | value

    def serialize(self) -> dict[str, Any]:
        return {"switches": self.switches, "display": self.display}

    def deserialize(self, state: dict[str, Any]) -> None:
        for key in ("switches", "display"):
            if key not in state:
                raise ValueError(f"switch register snapshot missing {key!r}")
        self.switches, self.display = state["switches"], state["display"]
