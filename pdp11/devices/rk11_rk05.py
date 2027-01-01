# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
RK05 cartridge disk + RK11 controller emulation (spec §7, P0) — the
REFERENCE device implementation for all other drivers (§7).

Registers (octal word offsets from base 177400):
    RKDS  177400  drive status      (read-only, reset 000000)
    RKER  177402  error register    (read-only, cleared by control reset)
    RKCS  177404  control/status    (read/write, reset 000200 = DONE)
    RKWC  177406  word count        (read/write, two's-complement)
    RKBA  177410  bus address       (read/write)
    RKDA  177412  disk address      (read/write)
    RKMR  177414  maintenance       (unused, stubbed)

RKCS bit layout (PDP-11 Peripherals Handbook, RK11 section):
    <15>   ERROR  read-only, cleared by GO            0o100000
    <7>    DONE   read-only, 1 when idle/complete      0o000200
    <6>    IE     interrupt enable, read/write        0o000100
    <5:4>  bus address bits 17-16, read/write         0o000060
    <3:1>  function code, read/write                  0o000016
    <0>    GO     write strobe, reads back 0           0o000001
Function codes: 0 control reset, 1 write, 2 read, 3 write check, 4 seek,
5 read check, 6 drive reset, 7 write lock.

Interrupt: vector 000220 at BR5, requested once per completed command while
IE is set, and when IE is set with DONE already up. SEEK and DRIVE RESET only
start the heads moving: DONE comes up at once, so other drives can be used
meanwhile, and there is a second interrupt when the heads arrive, with RKCS <13>
(search complete) set. RKDS <15:13> says which drive an interrupt was for.

RKDA layout: <15:13> drive select, <12:5> cylinder, <4> surface,
<3:0> sector. RK05 geometry: 2 surfaces x 203 cylinders x 12 sectors of
512 bytes, raw container, no header (§16 — disk_images/container.py;
the 4879-sector container holds 4872 geometry-addressable sectors plus
spare sectors, per the spec's own §16 note).

Transfer model (§5.6, deterministic): a READ/WRITE command moves data one
16-bit word at a time through NPR cycle stealing — dma_request() is
asserted while a transfer is active and tick() moves exactly one word
per call through the DMAHost bus face (one stolen cycle per word, §5.5,
charged by board.service_dma). Whole 512-byte sectors are buffered in
the controller; RKDA auto-increments across sectors until RKWC is
exhausted, then DONE is set and (if IE) vector 220 fires. Writing part of a
sector fills the rest of it with zeros. SEEK schedules completion through
SystemClock after a cylinder-distance-dependent delay — never a wall-clock read.

Up to 8 drives. Register bits follow SIMH pdp11_rk.c. Simplification: READ
CHECK always succeeds.

References:
    PDP-11 Peripherals Handbook (1976), RK11 section (§21);
    RK11/RK05 engineering drawings EK-RK110-MM-001.
"""

from __future__ import annotations

import logging
from typing import Any

from pdp11.bus.abstract_bus import BusDevice, BusInit, DMAHost
from pdp11.disk_images.container import (
    RK05_CYLINDERS,
    RK05_SECTOR,
    RK05_SECTORS_PER_TRACK,
    RK05_SURFACES,
    RawDiskImage,
    rk05_sector_address,
)
from pdp11.system_clock import SystemClock

_log = logging.getLogger(__name__)

# -- register window (octal byte offsets from base) ---------------------------
RK11_BASE = 0o177400
RKDS = 0o00   # drive status
RKER = 0o02   # error register
RKCS = 0o04   # control/status
RKWC = 0o06   # word count
RKBA = 0o10   # bus address
RKDA = 0o12   # disk address
RKMR = 0o14   # maintenance (stubbed)

# -- RKCS bits ------------------------------------------------------------------
RKCS_ERROR = 0o100000   # <15> any error (read-only)
RKCS_HARD = 0o040000    # <14> hard error (read-only)
RKCS_SCP = 0o020000     # <13> search complete: a seek ended (read-only)
RKCS_INH = 0o004000     # <11> inhibit bus address increment
RKCS_DONE = 0o000200    # <7>  ready / command complete (read-only)
RKCS_IE = 0o000100      # <6>  interrupt enable
RKCS_MEX = 0o000060     # <5:4> bus address bits 17-16
RKCS_FCT_MASK = 0o000016  # <3:1> function code
RKCS_FCT_SHIFT = 1
RKCS_GO = 0o000001      # <0>  GO strobe (reads 0)
RKCS_RW = RKCS_INH | RKCS_IE | RKCS_MEX | RKCS_FCT_MASK

# -- function codes (RKCS <3:1>) --------------------------------------------------
FCT_RESET = 0o0          # control reset
FCT_WRITE = 0o1
FCT_READ = 0o2
FCT_WRITE_CHECK = 0o3    # compare memory with the pack, no transfer
FCT_SEEK = 0o4
FCT_READ_CHECK = 0o5     # verify checksums, no transfer
FCT_DRIVE_RESET = 0o6
FCT_WRITE_LOCK = 0o7

VECTOR = 0o000220   # RK11 interrupt vector
BR_LEVEL = 5        # BR5

# -- RKDS bits -------------------------------------------------------------------
RKDS_WLK = 0o000040    # <5>  write locked
RKDS_READY = 0o000700  # <8:6> sector counter OK, drive ready, access ready
RKDS_RK05 = 0o004000   # <11> always set for an RK05
RKDS_ACCESS = 0o000100 # <6>  heads settled
RKDS_ID_SHIFT = 13     # <15:13> drive that interrupted

MAX_DRIVES = 8

# -- RKER bits -------------------------------------------------------------------
RKER_WCE = 0o000001    # write-check mismatch (soft)
RKER_NXS = 0o000040    # nonexistent sector
RKER_NXC = 0o000100    # nonexistent cylinder
RKER_NXD = 0o000200    # nonexistent disk (no cartridge)
RKER_NXM = 0o002000    # nonexistent memory
RKER_WLO = 0o020000    # write to a locked drive
RKER_DRE = 0o100000    # drive error: it was still seeking
RKER_HARD = 0o177740   # any of these also sets RKCS<14>

# -- RKDA fields -----------------------------------------------------------------
RKDA_DRIVE_MASK = 0o160000
RKDA_DRIVE_SHIFT = 13
RKDA_CYL_MASK = 0o017740
RKDA_CYL_SHIFT = 5
RKDA_SURF = 0o000020
RKDA_SECT_MASK = 0o000017

WORDS_PER_SECTOR = RK05_SECTOR // 2   # 256 words per 512-byte sector

# Seek time model (§5.6): base overhead + per-cylinder of head travel,
# ~25 ms worst case at 150 ns/bus-cycle — approximation, SIMH cross-check §22.4.
SEEK_BASE_CYCLES = 0o11610     # 5000
SEEK_PER_CYL_CYCLES = 0o1440   # 800


def next_disk_address(da: int) -> int:
    """RKDA auto-increment across sectors, wrapping surface then cylinder
    per the RK05 geometry (v1 keeps the drive-select bits)."""
    cyl = (da & RKDA_CYL_MASK) >> RKDA_CYL_SHIFT
    surf = 1 if da & RKDA_SURF else 0
    sect = (da & RKDA_SECT_MASK) + 1
    if sect >= RK05_SECTORS_PER_TRACK:
        sect = 0
        surf += 1
        if surf >= RK05_SURFACES:
            surf = 0
            cyl += 1
    return (da & RKDA_DRIVE_MASK) | (cyl << RKDA_CYL_SHIFT) | (surf * RKDA_SURF) | sect


class RK05:
    """One RK05 drive unit behind the RK11: geometry, head position, and
    sector I/O against the raw container (§16)."""

    def __init__(self, image: RawDiskImage | None = None) -> None:
        self.image = image
        self.cylinder = 0          # current head position
        self.seek_end: int | None = None   # clock cycle at which a seek ends
        self.locked = False        # by the WRITE LOCK command
        self.sectors_read = 0      # debugger statistics (§14)
        self.sectors_written = 0

    @property
    def loaded(self) -> bool:
        """True when a cartridge (container) is loaded in the drive."""
        return self.image is not None

    def seek_delay(self, target_cylinder: int) -> int:
        """Deterministic seek time in bus cycles: base + per-cylinder travel."""
        return SEEK_BASE_CYCLES + abs(target_cylinder - self.cylinder) * SEEK_PER_CYL_CYCLES

    def check_address(self, da: int) -> tuple[int, int, int]:
        """Decode RKDA -> (cylinder, surface, sector); ValueError if the
        address is not a valid RK05 position."""
        cyl = (da & RKDA_CYL_MASK) >> RKDA_CYL_SHIFT
        surf = 1 if da & RKDA_SURF else 0
        sect = da & RKDA_SECT_MASK
        if cyl >= RK05_CYLINDERS or sect >= RK05_SECTORS_PER_TRACK:
            raise ValueError(f"RKDA out of range: cyl={cyl} surf={surf} sect={sect}")
        return cyl, surf, sect

    def read_sector(self, da: int) -> bytes:
        """Read the sector named by RKDA from the pack (512 bytes)."""
        cyl, surf, sect = self.check_address(da)
        self.sectors_read += 1
        assert self.image is not None
        return self.image.read_sector(rk05_sector_address(cyl, surf, sect))

    def write_sector(self, da: int, payload: bytes) -> None:
        """Write one full sector to the pack and flush the container, so a
        host-side crash never loses a written sector (lossless §16)."""
        cyl, surf, sect = self.check_address(da)
        self.sectors_written += 1
        assert self.image is not None
        self.image.write_sector(rk05_sector_address(cyl, surf, sect), payload)
        self.image.flush()

    _STATE = ("cylinder", "seek_end", "locked", "sectors_read", "sectors_written")

    def serialize(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in self._STATE} | {
            "image_path": self.image.path if self.image else None}

    def deserialize(self, state: dict[str, Any]) -> None:
        for name in self._STATE:
            if name not in state:
                raise ValueError(f"RK05 snapshot missing {name!r}")
            setattr(self, name, state[name])


class RK11(BusDevice):
    """RK11 controller: register file (window 177400-177417) plus the
    tick()/scheduled-event transfer state machine (§7 design rule)."""

    window_size = 0o20          # 8 word registers = 16 bytes
    name = "RK11"

    def __init__(self, clock: SystemClock, bus: DMAHost, *drives: RK05,
                 base: int = RK11_BASE) -> None:
        if len(drives) > MAX_DRIVES:
            raise ValueError(f"the RK11 takes at most {MAX_DRIVES} drives")
        self._clock = clock
        self._bus = bus             # DMAHost: the bus face transfers go through
        self.base = base
        self.drives = (*drives, *(RK05() for _ in range(MAX_DRIVES - len(drives))))
        self.rker = 0
        self.rkcs = RKCS_DONE
        self.rkwc = 0
        self.rkba = 0
        self.rkda = 0
        self._active = False        # a READ/WRITE transfer holds the NPR line
        self._writing = False
        self._checking = False      # WRITE CHECK in progress
        self._buffer = bytearray(RK05_SECTOR)
        self._buf_pos = 0           # words moved within the current sector
        self._remaining = 0         # words left per RKWC
        self._unit = 0              # drive of the last command
        self._arrived = 0           # drives whose seek ended, one bit each, not yet reported
        self._controller_event = False   # a command-complete interrupt is due
        self._interrupting_drive = 0     # RKDS <15:13>
        self.reset()

    # -- lifecycle -------------------------------------------------------------
    def reset(self) -> None:
        """Bus init: registers to reset values, any transfer aborted,
        DONE set (the controller is ready). Seeks in progress finish."""
        self.rkcs = RKCS_DONE
        self.rker = 0
        self.rkwc = 0
        self.rkba = 0
        self.rkda = 0
        self._active = False
        self._writing = False
        self._checking = False
        self._buffer = bytearray(RK05_SECTOR)
        self._buf_pos = 0
        self._remaining = 0
        self._arrived = 0
        self._controller_event = False

    @property
    def drive(self) -> RK05:
        """The drive selected in RKDA."""
        return self.drives[self.rkda >> RKDA_DRIVE_SHIFT]

    # -- register window ---------------------------------------------------------
    def read_word(self, offset: int) -> int:
        reg = offset & 0o177776          # register index = offset >> 1
        if reg == RKDS:
            return self._status()
        if reg == RKER:
            return self.rker & 0o177777
        if reg == RKCS:
            return self.rkcs & 0o177777   # GO reads back 0 (stored cleared)
        if reg == RKWC:
            return self.rkwc & 0o177777
        if reg == RKBA:
            return self.rkba & 0o177777
        if reg == RKDA:
            return self.rkda & 0o177777
        return 0                          # RKMR maintenance: stubbed

    def write_word(self, offset: int, value: int) -> None:
        reg = offset & 0o177776
        v = value & 0o177777
        if reg == RKWC:
            self.rkwc = v
        elif reg == RKBA:
            self.rkba = v
        elif reg == RKDA:
            if self.rkcs & RKCS_DONE:
                self.rkda = v
        elif reg == RKCS:
            if not v & RKCS_IE:
                self._arrived = 0
                self._controller_event = False
            elif self.rkcs & (RKCS_DONE | RKCS_IE) == RKCS_DONE:
                self._controller_event = True
            self.rkcs = (self.rkcs & ~RKCS_RW) | (v & RKCS_RW)
            if v & RKCS_GO and self.rkcs & RKCS_DONE:   # ignored while busy
                self.rkcs &= ~(RKCS_DONE | RKCS_ERROR | RKCS_HARD | RKCS_SCP)
                self._controller_event = False
                self.rker &= RKER_HARD                  # soft errors clear on GO
                self._go((v & RKCS_FCT_MASK) >> RKCS_FCT_SHIFT)
        # RKDS read-only, RKMR stubbed: writes ignored

    def read_byte(self, offset: int) -> int:
        word = self.read_word(offset & 0o177776)
        return word & 0o377 if offset % 2 == 0 else (word >> 8) & 0o377

    def write_byte(self, offset: int, value: int) -> None:
        reg = offset & 0o177776
        cur = self.read_word(reg)
        if offset % 2 == 0:
            self.write_word(reg, (cur & 0o177400) | (value & 0o377))
        else:
            self.write_word(reg, (cur & 0o000377) | ((value & 0o377) << 8))

    # -- command dispatch ----------------------------------------------------------
    def _go(self, fct: int) -> None:
        """GO strobe: start a command. (DONE/ERROR were already cleared and
        IE/function stored by the caller; here the transfer state resets.)"""
        self._active = False
        _log.debug("RK11 GO function %o", fct)
        if fct == FCT_RESET:
            self.reset()
            return
        self._unit = self.rkda >> RKDA_DRIVE_SHIFT
        drive = self.drive
        if not drive.loaded:
            self._error(RKER_NXD)
        elif drive.seek_end is not None:
            self._error(RKER_DRE)
        elif fct == FCT_WRITE_LOCK:
            drive.locked = True
            self._complete()
        elif fct == FCT_DRIVE_RESET:
            drive.locked = False
            self._seek(drive, 0)
        elif self.rkda & RKDA_SECT_MASK >= RK05_SECTORS_PER_TRACK:
            self._error(RKER_NXS)
        elif (self.rkda & RKDA_CYL_MASK) >> RKDA_CYL_SHIFT >= RK05_CYLINDERS:
            self._error(RKER_NXC)
        elif fct == FCT_SEEK:
            self._seek(drive, (self.rkda & RKDA_CYL_MASK) >> RKDA_CYL_SHIFT)
        elif fct == FCT_WRITE and drive.locked:
            self._error(RKER_WLO)
        elif fct == FCT_READ_CHECK:
            self._complete()
        else:
            self._begin_transfer(fct)

    def _status(self) -> int:
        """RKDS, derived from the selected drive."""
        drive = self.drive
        status = RKDS_RK05 | self._interrupting_drive << RKDS_ID_SHIFT
        if drive.loaded:
            status |= RKDS_READY | (RKDS_WLK if drive.locked else 0)
            if drive.seek_end is not None:
                status &= ~RKDS_ACCESS
        return status

    def _seek(self, drive: RK05, target: int) -> None:
        """Start the heads moving; the controller is free again at once."""
        delay = drive.seek_delay(target)
        drive.cylinder = target
        drive.seek_end = self._clock.cycle + delay
        self._clock.schedule(delay, self._seek_done)
        self._complete()

    def _seek_done(self) -> None:
        """Clock event: the heads of some drive have arrived."""
        for unit, drive in enumerate(self.drives):
            if drive.seek_end is not None and drive.seek_end <= self._clock.cycle:
                drive.seek_end = None
                self.rkcs |= RKCS_SCP
                if self.rkcs & RKCS_IE:
                    self._arrived |= 1 << unit

    def _begin_transfer(self, fct: int) -> None:
        """READ/WRITE/WRITE CHECK on a valid address: set up the word count
        (RKWC is two's complement; 0 means 65536 words), prime the sector
        buffer, and assert the NPR line."""
        self._writing = fct == FCT_WRITE
        self._checking = fct == FCT_WRITE_CHECK
        n = (0o200000 - self.rkwc) & 0o177777
        self._remaining = n if n else 0o200000     # RKWC=0 -> full 64K words
        self._load_sector()
        self._active = True

    def _load_sector(self) -> None:
        """Prime the controller buffer: with the sector to read, or with zeros
        for a write, which is what the end of a partly written sector gets."""
        self._buffer = bytearray(RK05_SECTOR) if self._writing \
            else bytearray(self.drive.read_sector(self.rkda))
        self._buf_pos = 0

    def _complete(self) -> None:
        """Command completion: set DONE; the BR5/220 request asserts while
        DONE & IE."""
        self.rkcs |= RKCS_DONE
        self._controller_event = bool(self.rkcs & RKCS_IE)

    def _error(self, bit: int) -> None:
        """Record an error in RKER, set RKCS ERROR + DONE; the interrupt
        still fires if IE is set."""
        self.rker |= bit
        self._active = False
        self.rkcs |= RKCS_ERROR | (RKCS_HARD if bit & RKER_HARD else 0)
        self._complete()
        _log.info("RK11 error %o (RKER now %o)", bit, self.rker)

    # -- NPR cycle stealing (§5.5/§6.1) ----------------------------------------------
    def dma_request(self) -> bool:
        """Assert the NPR line while a READ/WRITE transfer is active."""
        return self._active

    def tick(self) -> None:
        """Move ONE word through the bus (one stolen cycle, charged by
        board.service_dma): reads push buffer -> memory, writes pull
        memory -> buffer. At a sector boundary the buffer is committed
        (write) and RKDA auto-increments while words remain."""
        if not self._active:
            return
        i = self._buf_pos
        addr = ((self.rkcs & RKCS_MEX) << 12) | self.rkba
        try:
            if self._writing or self._checking:
                w = self._bus.read_word(addr)               # one bus cycle
                if self._writing:
                    self._buffer[2 * i] = w & 0o377
                    self._buffer[2 * i + 1] = (w >> 8) & 0o377
                elif w != self._buffer[2 * i] | (self._buffer[2 * i + 1] << 8):
                    self._error(RKER_WCE)
                    return
            else:
                w = self._buffer[2 * i] | (self._buffer[2 * i + 1] << 8)
                self._bus.write_word(addr, w)               # one bus cycle
        except BusInit:
            self._error(RKER_NXM)
            return
        if not self.rkcs & RKCS_INH:
            addr += 2
            self.rkba = addr & 0o177777
            self.rkcs = (self.rkcs & ~RKCS_MEX) | ((addr >> 12) & RKCS_MEX)
        self.rkwc = (self.rkwc + 1) & 0o177777
        self._buf_pos = i + 1
        self._remaining -= 1
        if self._remaining == 0 or self._buf_pos >= WORDS_PER_SECTOR:
            if self._writing:
                self.drive.write_sector(self.rkda, bytes(self._buffer))
            self.rkda = next_disk_address(self.rkda)   # past the sector just done
            if self._remaining == 0:
                self._active = False
                self._complete()
            elif (self.rkda & RKDA_CYL_MASK) >> RKDA_CYL_SHIFT >= RK05_CYLINDERS:
                self._error(RKER_NXC)                  # ran off the end of the pack
            else:
                self._load_sector()

    # -- interrupts (§6.1: polled by the bus arbiter) --------------------------------
    def interrupt_pending(self) -> tuple[int, int] | None:
        if self._controller_event or self._arrived:
            return (VECTOR, BR_LEVEL)
        return None

    def interrupt_acknowledged(self, vector: int) -> None:
        """Each event interrupts once: the controller's first, then the drives
        that finished seeking, lowest first."""
        if self._controller_event:
            self._controller_event = False
            self._interrupting_drive = self._unit
        else:
            lowest = self._arrived & -self._arrived
            self._arrived &= ~lowest
            self._interrupting_drive = lowest.bit_length() - 1

    # -- snapshot contract (§15) --------------------------------------------------------
    def serialize(self) -> dict[str, Any]:
        return {
            "base": self.base,
            "rker": self.rker, "rkcs": self.rkcs,
            "rkwc": self.rkwc, "rkba": self.rkba, "rkda": self.rkda,
            "active": self._active, "writing": self._writing,
            "checking": self._checking,
            "buf_pos": self._buf_pos, "remaining": self._remaining,
            "buffer": bytes(self._buffer).hex(),
            "unit": self._unit, "arrived": self._arrived,
            "controller_event": self._controller_event,
            "interrupting_drive": self._interrupting_drive,
            "drives": [drive.serialize() for drive in self.drives],
        }

    def deserialize(self, state: dict[str, Any]) -> None:
        keys = ("base", "rker", "rkcs", "rkwc", "rkba", "rkda", "active",
                "writing", "checking", "buf_pos", "remaining", "buffer", "unit",
                "arrived", "controller_event", "interrupting_drive", "drives")
        for key in keys:
            if key not in state:
                raise ValueError(f"RK11 snapshot missing {key!r}")
        self.base = state["base"]
        self.rker = state["rker"]
        self.rkcs = state["rkcs"]
        self.rkwc = state["rkwc"]
        self.rkba = state["rkba"]
        self.rkda = state["rkda"]
        self._active = state["active"]
        self._writing = state["writing"]
        self._checking = state["checking"]
        self._buf_pos = state["buf_pos"]
        self._remaining = state["remaining"]
        self._buffer = bytearray(bytes.fromhex(state["buffer"]))
        self._unit = state["unit"]
        self._arrived = state["arrived"]
        self._controller_event = state["controller_event"]
        self._interrupting_drive = state["interrupting_drive"]
        for drive, saved in zip(self.drives, state["drives"], strict=True):
            drive.deserialize(saved)
        # the container itself is re-attached by the host (main.py) in M8;
        # v1 restores controller state and records the image path
