# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
BusDevice — the universal hardware-object contract (spec §6.1).

Every peripheral, memory block, and bus controller implements this abstract
base class. Read/write methods word and byte granularity, and accept bus
relative (octal) offsets into the device's own register window, not physical
addresses, which keeps devices agnostic of which bus or machine they're on.

Serialization (spec §15) is part of this contract: every device must be able
to state-dump and restore, so snapshot tests can enforce that no device is
silently omitted from BusDevice.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Protocol

from pdp11.cpu.trap_requests import TRAP_NXM


class DMAHost(Protocol):
    """The bus face a DMA-capable device drives its transfers through
    (§5.5/§6.1): word-granularity access to physical bus addresses while it
    holds the NPR grant. SystemBoard satisfies this structurally; devices
    depend only on this bus-layer contract and never import the board
    (layering, §3 — no cpu↔devices↔board imports)."""

    def read_word(self, addr: int) -> int: ...
    def write_word(self, addr: int, value: int) -> None: ...
    def read_byte(self, addr: int) -> int: ...
    def write_byte(self, addr: int, value: int) -> None: ...


class BusInit(Exception):
    """Nothing answered a bus access, or the access was not allowed (§5.5).
    Devices and memory raise it; CPU.step turns it into a trap. `request` is the
    trap to take and `cpu_error` the CPU error register bit to set (both from
    cpu/trap_requests.py)."""

    def __init__(self, message: str = "", *, request: int = TRAP_NXM,
                 cpu_error: int = 0) -> None:
        super().__init__(message)
        self.request = request
        self.cpu_error = cpu_error


class BusDevice(ABC):
    """Anything attached to a bus — device, memory, or bus-to-bus adapter."""

    # -- register window (subclass overrides in class body) ----------------
    #: Size of the register window in BYTES (octal constants per §10).
    window_size: int = 0
    #: Human-readable name for logs/debugger ("DL11", "RK11", ...).
    name: str = "???"

    # -- required bus-facing operations ------------------------------------
    @abstractmethod
    def read_word(self, offset: int) -> int:
        """Read a 16-bit word at `offset` (0-based into this device's window)."""

    @abstractmethod
    def write_word(self, offset: int, value: int) -> None:
        """Write a 16-bit word. Bit <15:0> only; masks are the device's job."""

    @abstractmethod
    def read_byte(self, offset: int) -> int:
        """Read an 8-bit byte. Byte access is legal on the low or high half
        of a word (e.g., the DL11 console's RBUF/XBUF) — per §6.2."""

    @abstractmethod
    def write_byte(self, offset: int, value: int) -> None:
        """Write an 8-bit byte (bit <7:0> only)."""

    # -- optional capabilities (default-raise, devices override) ----------
    def dma_request(self) -> bool:
        """Device wants the bus as master (NPR on Unibus, BDMG on Q-Bus).
        Default: device cannot DMA; DMA-capable devices override."""
        return False

    def interrupt_pending(self) -> tuple[int, int] | None:
        """
        Device has an interrupt outstanding: return (vector, ipl) if it does,
        None if not. Polled by the bus arbiter — not by the CPU directly
        (§6.1: keep devices and CPU separate; the bus is the middleman).
        """
        return None

    #: Vectors already granted to the CPU whose request line is still up.
    int_acked: frozenset[int] = frozenset()

    def interrupt_requests(self) -> list[tuple[int, int]]:
        """Every (vector, ipl) this device is asserting, highest priority
        first. Devices with two vectors (DL11, PC11, DZ11) override this, so
        that acknowledging one does not hide the other."""
        req = self.interrupt_pending()
        return [] if req is None else [req]

    def interrupt_acknowledged(self, vector: int) -> None:
        """The CPU took this interrupt. The request stays quiet until the
        condition drops and returns, or the device calls rearm_interrupt()."""
        self.int_acked = self.int_acked | {vector}

    def rearm_interrupt(self, vector: int) -> None:
        """A new event happened (command complete, clock tick): interrupt
        again even if the DONE bit never dropped in between."""
        if vector in self.int_acked:
            self.int_acked = self.int_acked - {vector}

    def reset(self) -> None:
        """Handle a CPU RESET instruction / bus-init condition (§6.1).
        Overridden by devices with nontrivial reset state (RK11, RH70...)."""

    def tick(self) -> None:
        """Optional per-quantum state advance — devices that need clocking
        (tape motion, disk rotation, debounce) override this."""

    # -- snapshot contract (spec §15, mandatory for every device) ---------
    @abstractmethod
    def serialize(self) -> dict[str, Any]:
        """Return a JSON-safe dict of this device's full state."""

    @abstractmethod
    def deserialize(self, state: dict[str, Any]) -> None:
        """Restore state previously returned by serialize().
        Implementations must validate keys; a snapshot from a different
        profile version raises ValueError."""


class InterruptArbiter:
    """Interrupt grant logic shared by the Unibus (BR/BG) and the Q-Bus
    (BIRQ/BIAK): highest level wins, ties go to the lowest slot. A request is
    granted once; the grant is remembered on the device until it re-requests."""

    level_min = 4        # both buses use levels 4-7 (PSW IPL scale)
    level_max = 7

    def __init__(self) -> None:
        self.devices: list[BusDevice] = []       # slot order = daisy-chain order
        self._granted: BusDevice | None = None

    def grant_interrupt(self) -> tuple[int, int] | None:
        """Return the winning (vector, level), or None."""
        best: tuple[int, int] | None = None
        best_level = -1
        for dev in self.devices:
            requests = dev.interrupt_requests()
            acked = dev.int_acked
            if acked:                            # forget grants whose request dropped
                acked = dev.int_acked = acked.intersection(v for v, _ in requests)
            for vector, level in requests:
                if vector in acked or not self.level_min <= level <= self.level_max:
                    continue
                if level > best_level:           # strictly greater: first max wins
                    best = (vector, level)
                    best_level = level
                    self._granted = dev
        return best

    def acknowledge_interrupt(self, vector: int) -> None:
        """The CPU took the interrupt last returned by grant_interrupt()."""
        if self._granted is not None:
            self._granted.interrupt_acknowledged(vector)
