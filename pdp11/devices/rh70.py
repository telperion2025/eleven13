# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
The RH70 Massbus controller of the 11/70 (spec §7), as far as it is the same for
disks (rh70_rp.py) and tapes (rh70_tu.py). Registers and bits: bus/massbus.py.

The controller owns RHCS1, RHWC, RHBA, RHCS2, RHDB, RHBAE and RHCS3; every other
register is in the selected drive. It performs one data transfer at a time and
moves one word per stolen bus cycle, straight to 22-bit physical memory.

Interrupts, at BR5: when a transfer ends, when IE and DONE are written together,
and while an attention or error is up with DONE and IE set. Taking the interrupt
clears IE.

Follows SIMH pdp11_rh.c.
"""

from __future__ import annotations

from abc import abstractmethod
from typing import Any

from pdp11.bus.abstract_bus import BusDevice, BusInit, DMAHost
from pdp11.bus.massbus import (
    BR_LEVEL,
    CS1_DONE,
    CS1_DVA,
    CS1_FNC_MASK,
    CS1_FNC_SHIFT,
    CS1_GO,
    CS1_IE,
    CS1_SC,
    CS1_TRE,
    CS1_UAE_MASK,
    CS1_UAE_SHIFT,
    CS2_CLR,
    CS2_ERR,
    CS2_IR,
    CS2_NED,
    CS2_NEM,
    CS2_OR,
    CS2_PGE,
    CS2_RW,
    CS2_UAI,
    CS2_UNIT_MASK,
    CS2_WCE,
    CS3_ERR,
    CS3_RW,
    CS3_WCE,
    FNC_FIRST_TRANSFER,
    RHBA,
    RHCS1,
    RHCS2,
    RHDB,
    RHWC,
    RPAS,
)
from pdp11.system_clock import SystemClock

# What a data transfer does with each word
TO_MEMORY, FROM_MEMORY, COMPARE = range(3)


class MassbusController(BusDevice):
    """Registers, word transfers and interrupts. A subclass adds the drives."""

    vector: int                          # interrupt vector
    bae_offset: int                      # RHBAE; RHCS3 is the next register

    def __init__(self, clock: SystemClock, dma: DMAHost, base: int) -> None:
        self._clock = clock
        self._dma = dma                  # massbus_host: 22-bit physical addresses
        self.base = base
        self._clear()
        self._reset_drives()

    def _clear(self) -> None:
        self.ie = False
        self.done = True
        self.transfer_error = False
        self.wc = 0
        self.ba = 0                      # 22 bits: RHBAE and RHBA together
        self.cs2 = 0
        self.cs3 = 0
        self.db = 0
        self.interrupt = False           # a transfer ended, or software asked for one
        self._active = False             # words are moving
        self._direction = TO_MEMORY
        self._buffer = bytearray()
        self._position = 0               # words done in the buffer

    def reset(self) -> None:
        self._clock.cancel_owned_by(self)
        self._clear()
        self._reset_drives()

    # -- what the drives do ------------------------------------------------------------
    @abstractmethod
    def _reset_drives(self) -> None:
        """Massbus initialise."""

    @abstractmethod
    def _unit_exists(self, unit: int) -> bool:
        """Does a drive answer to this number in RHCS2?"""

    @abstractmethod
    def _attention_summary(self) -> int:
        """One bit per drive that asks for attention."""

    @abstractmethod
    def _clear_attention(self, mask: int) -> None:
        """Clear the attention bits set in `mask`."""

    @abstractmethod
    def _drive_cs1(self) -> int:
        """RHCS1 <5:0>, which is in the selected drive: last command, GO."""

    @abstractmethod
    def _read_drive(self, reg: int) -> int:
        """Read a register of the selected drive."""

    @abstractmethod
    def _write_drive(self, reg: int, value: int) -> None:
        """Write a register of the selected drive."""

    @abstractmethod
    def _command(self, function: int, go: bool) -> bool:
        """Give the selected drive a command. True if it has started it."""

    @abstractmethod
    def _buffer_done(self, stop: bool) -> None:
        """All words of the buffer have moved, or the transfer must stop."""

    # -- registers ---------------------------------------------------------------------
    def _selected(self) -> bool:
        """Does the drive selected in RHCS2 exist? A missing one is an error."""
        if self._unit_exists(self.cs2 & CS2_UNIT_MASK):
            return True
        self.cs2 |= CS2_NED
        return False

    @property
    def special_condition(self) -> bool:
        return (self.transfer_error or bool(self.cs2 & CS2_ERR)
                or self._attention_summary() != 0)

    def read_word(self, offset: int) -> int:
        reg = offset & ~1
        if reg == RHWC:
            return self.wc
        if reg == RHBA:
            return self.ba & 0o177777
        if reg == RHCS2:
            return self.cs2 | CS2_IR | CS2_OR
        if reg == RHDB:
            return self.db
        if reg == self.bae_offset:
            return self.ba >> 16
        if reg == self.bae_offset + 2:
            return self.cs3 | (CS1_IE if self.ie else 0)
        present = self._selected()
        if reg == RHCS1:
            value = self.ba >> 16 << CS1_UAE_SHIFT & CS1_UAE_MASK
            if present:
                value |= self._drive_cs1() | CS1_DVA
            for flag, bit in ((self.ie, CS1_IE), (self.done, CS1_DONE),
                              (self.transfer_error or self.cs2 & CS2_ERR, CS1_TRE),
                              (self.special_condition, CS1_SC)):
                if flag:
                    value |= bit
            return value
        if reg == RPAS:
            return self._attention_summary()
        return self._read_drive(reg) if present else 0

    def read_byte(self, offset: int) -> int:
        word = self.read_word(offset)
        return word >> 8 if offset & 1 else word & 0o377

    def write_word(self, offset: int, value: int) -> None:
        self._write(offset, value, low=True, high=True)

    def write_byte(self, offset: int, value: int) -> None:
        if offset & 1:
            self._write(offset & ~1, value << 8, low=False, high=True)
        else:
            self._write(offset, value, low=True, high=False)

    def _write(self, reg: int, value: int, *, low: bool, high: bool) -> None:
        """Write a register, or one byte of it (then the rest of `value` is 0)."""
        def merge(old: int) -> int:
            return (value if low else old) & 0o377 | (value if high else old) & 0o177400

        if reg == RHCS1:
            self._write_cs1(value, low=low, high=high)
        elif reg == RHWC:
            self.wc = merge(self.wc)
        elif reg == RHBA:
            self.ba = self.ba & 0o17600000 | merge(self.ba & 0o177777) & ~1
        elif reg == RHCS2:
            if value & CS2_CLR:
                self.reset()
            else:
                self.cs2 = self.cs2 & ~CS2_RW | merge(self.cs2) & CS2_RW
        elif reg == RHDB:
            self.db = merge(self.db)
        elif reg == self.bae_offset:
            if low:
                self.ba = self.ba & 0o177777 | (value & 0o77) << 16
        elif reg == self.bae_offset + 2:
            if low:
                self.cs3 = self.cs3 & ~CS3_RW | value & CS3_RW & ~CS1_IE
                self.ie = bool(value & CS1_IE)
        elif reg == RPAS:
            self._clear_attention(value)
        elif self._selected():           # drives do not see that it is a byte write
            self._write_drive(reg, value)

    def _write_cs1(self, value: int, *, low: bool, high: bool) -> None:
        if value & CS1_TRE:
            self._clear_errors()
        if high and self.done:
            extension = (value & CS1_UAE_MASK) >> CS1_UAE_SHIFT
            self.ba = self.ba & ~(3 << 16) | extension << 16
        if not low:
            return
        if value & CS1_DONE and value & CS1_IE:
            self.interrupt = True
        self.ie = bool(value & CS1_IE)
        function = (value & CS1_FNC_MASK) >> CS1_FNC_SHIFT
        is_transfer = bool(value & CS1_GO) and function >= FNC_FIRST_TRANSFER
        if is_transfer and not self.done:
            self.cs2 |= CS2_PGE
        elif self._selected() and self._command(function, bool(value & CS1_GO)) and is_transfer:
            self._clear_errors()
            self.done = False

    def _clear_errors(self) -> None:
        self.transfer_error = False
        self.cs2 &= ~CS2_ERR
        self.cs3 &= ~CS3_ERR

    # -- data transfer ----------------------------------------------------------------------
    def _move(self, buffer: bytearray, direction: int) -> None:
        """Start moving the words of `buffer`."""
        self._buffer = buffer
        self._direction = direction
        self._position = 0
        self._active = True

    def dma_request(self) -> bool:
        return self._active

    def tick(self) -> None:
        """Move one word: one stolen bus cycle."""
        if not self._active:
            return
        at = 2 * self._position
        try:
            if self._direction == TO_MEMORY:
                self._dma.write_word(self.ba, self._buffer[at] | self._buffer[at + 1] << 8)
            else:
                self.db = self._dma.read_word(self.ba)
                if self._direction == FROM_MEMORY:
                    self._buffer[at:at + 2] = self.db.to_bytes(2, "little")
                elif self.db != self._buffer[at] | self._buffer[at + 1] << 8:
                    self.cs2 |= CS2_WCE
                    self.cs3 |= CS3_WCE
        except BusInit:
            self.cs2 |= CS2_NEM
            self._finish()
            return
        if not self.cs2 & CS2_UAI:
            self.ba = self.ba + 2 & 0o17777777
        self.wc = self.wc + 1 & 0o177777
        self._position += 1
        stop = self.wc == 0 or bool(self.cs2 & CS2_WCE)
        if stop or 2 * self._position >= len(self._buffer):
            self._buffer_done(stop)

    def _finish(self, error: bool = False) -> None:
        """End the data transfer. `error`: the drive had a problem with it."""
        self._active = False
        self.transfer_error = error or bool(self.cs2 & CS2_ERR)
        self.done = True
        self.interrupt = self.ie

    # -- interrupts ---------------------------------------------------------------------------
    def interrupt_pending(self) -> tuple[int, int] | None:
        if self.interrupt or self.ie and self.done and self.special_condition:
            return self.vector, BR_LEVEL
        return None

    def interrupt_acknowledged(self, vector: int) -> None:
        """Clearing IE drops the request, so the next one is always a new one."""
        self.ie = False
        self.interrupt = False

    # -- snapshot contract (§15) ------------------------------------------------------------------
    _STATE = ("base", "ie", "done", "transfer_error", "wc", "ba", "cs2", "cs3", "db", "interrupt",
              "_active", "_direction", "_position")

    def serialize(self) -> dict[str, Any]:
        return {name.lstrip("_"): getattr(self, name) for name in self._STATE} | {
            "buffer": bytes(self._buffer).hex()}

    def deserialize(self, state: dict[str, Any]) -> None:
        """The disks and tapes themselves are attached by the caller (main.py)."""
        for key in (*(name.lstrip("_") for name in self._STATE), "buffer"):
            if key not in state:
                raise ValueError(f"{self.name} snapshot missing {key!r}")
        for name in self._STATE:
            setattr(self, name, state[name.lstrip("_")])
        self._buffer = bytearray(bytes.fromhex(state["buffer"]))
