# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
RP04/RP06/RP07 and RM03/RM05 disks on the 11/70's RH70 Massbus controller (spec §7).
Register layout and bits: bus/massbus.py. The controller itself: rh70.py.

Each drive has its own registers and carries out seeks by itself, so several can
be positioning at once. A drive that finishes a seek, or finds an error, raises
its attention bit (RPAS). For a data transfer the drive first moves its heads to
RPDC (an implied seek); then the controller moves the words. RPDA and RPDC step
on across tracks and cylinders and point past the last sector afterwards.

There are always 8 drives, some of them without a pack, as in SIMH. Looking for
a missing drive would set an error in RHCS2 that interrupts the next seek;
RSX-11D then loses its first disk requests.

Behaviour follows SIMH pdp11_rh.c and pdp11_rp.c. Not modelled: write protection,
ECC, sector headers (READ HEADER returns data, WRITE HEADER does nothing).
"""

from __future__ import annotations

import logging
from typing import Any

from pdp11.bus.abstract_bus import DMAHost
from pdp11.bus.massbus import (
    CS1_FNC_SHIFT,
    CS2_UNIT_MASK,
    DS_ATA,
    DS_DPR,
    DS_DRY,
    DS_ERR,
    DS_LST,
    DS_MOL,
    DS_OFM,
    DS_PIP,
    DS_VV,
    ER1_AOE,
    ER1_IAE,
    ER1_ILF,
    ER1_RMR,
    ER1_UNS,
    FNC_DRIVE_CLEAR,
    FNC_NOP,
    FNC_OFFSET,
    FNC_PACK_ACK,
    FNC_PRESET,
    FNC_READ,
    FNC_READ_HEADER,
    FNC_RECALIBRATE,
    FNC_RELEASE,
    FNC_RETURN,
    FNC_SEARCH,
    FNC_SEEK,
    FNC_UNLOAD,
    FNC_WRITE,
    FNC_WRITE_CHECK,
    FNC_WRITE_HEADER,
    RH70_BASE,
    RH70_WINDOW,
    RHBAE,
    RPCC,
    RPDA,
    RPDA_FIELD_MASK,
    RPDA_MASK,
    RPDA_TRACK_SHIFT,
    RPDC,
    RPDC_MASK,
    RPDS,
    RPDT,
    RPER1,
    RPLA,
    RPMR,
    RPOF,
    RPOF_MASK,
    RPSN,
    SEARCH_CYCLES,
    SEEK_BASE_CYCLES,
    SEEK_PER_CYL_CYCLES,
    VECTOR_RP,
)
from pdp11.devices.rh70 import COMPARE, FROM_MEMORY, TO_MEMORY, MassbusController
from pdp11.disk_images.container import RP_GEOMETRY, RP_SECTOR, RawDiskImage
from pdp11.system_clock import SystemClock

_log = logging.getLogger(__name__)

MAX_DRIVES = 8

_TRANSFERS = (FNC_WRITE_CHECK, FNC_WRITE, FNC_WRITE_HEADER, FNC_READ, FNC_READ_HEADER)
_MOVES = (FNC_SEEK, FNC_SEARCH, FNC_RECALIBRATE, FNC_UNLOAD, FNC_OFFSET, FNC_RETURN)


RP06 = "RP06"
TYPE_CODES = {"RM03": 0o020024, "RP04": 0o020020, "RP06": 0o020022, "RM05": 0o020027,
              "RP07": 0o020042}            # RPDT
RP_REGISTER_SET = ("RP04", "RP06")         # the others, even the RP07, have the RM set

_DRIVE_STATE = ("function", "da", "dc", "offset", "maintenance", "holding", "er1", "cylinder",
                "volume_valid", "offset_mode", "last_sector", "attention", "busy_until",
                "sectors_read", "sectors_written")


class RPDrive:
    """One disk drive: its registers, head position and pack. The size of the
    pack says which drive type it is; an empty drive is an RP06."""

    def __init__(self, image: RawDiskImage | None = None) -> None:
        self.image = image
        self.kind = RP06 if image is None else next(
            name for name, g in RP_GEOMETRY.items() if g.sector_count == image.sector_count)
        self.geometry = RP_GEOMETRY[self.kind]
        self.function = 0            # last function code, as read back in RHCS1
        self.da = 0
        self.dc = 0
        self.offset = 0
        self.maintenance = 0
        self.holding = 0             # last value written to any register (RM type)
        self.er1 = 0
        self.cylinder = 0            # where the heads are
        self.volume_valid = False
        self.offset_mode = False
        self.last_sector = False
        self.attention = False
        self.busy_until: int | None = None   # clock cycle at which a head movement ends
        self.transferring = False
        self.sectors_read = 0        # debugger statistics (§14)
        self.sectors_written = 0

    @property
    def loaded(self) -> bool:
        return self.image is not None

    @property
    def busy(self) -> bool:
        return self.transferring or self.busy_until is not None

    @property
    def status(self) -> int:
        """RPDS."""
        ds = DS_DPR
        if self.loaded:
            ds |= DS_MOL | (DS_VV if self.volume_valid else 0) | (0 if self.busy else DS_DRY)
        for flag, bit in ((self.busy_until is not None and not self.transferring, DS_PIP),
                          (self.er1, DS_ERR), (self.attention, DS_ATA),
                          (self.offset_mode, DS_OFM), (self.last_sector, DS_LST)):
            if flag:
                ds |= bit
        return ds

    def reset(self) -> None:
        """Massbus initialise. The pack stays acknowledged."""
        self.function = self.da = self.dc = self.offset = 0
        self.maintenance = self.holding = self.er1 = self.cylinder = 0
        self.offset_mode = self.last_sector = self.attention = self.transferring = False
        self.busy_until = None

    def set_error(self, bit: int) -> None:
        self.er1 |= bit
        self.attention = True

    # -- addresses ---------------------------------------------------------------
    @property
    def track(self) -> int:
        return self.da >> RPDA_TRACK_SHIFT & RPDA_FIELD_MASK

    @property
    def sector(self) -> int:
        return self.da & RPDA_FIELD_MASK

    def address_valid(self, cylinder: int) -> bool:
        return (cylinder < self.geometry.cylinders and self.track < self.geometry.surfaces
                and self.sector < self.geometry.sectors)

    def block(self) -> int:
        """Sector number in the image of the addressed sector."""
        return (self.dc * self.geometry.surfaces + self.track) * self.geometry.sectors + self.sector

    def next_sector(self) -> None:
        """Step RPDA and RPDC on by one sector."""
        track, sector = self.track, self.sector + 1
        if sector >= self.geometry.sectors:
            track, sector = track + 1, 0
            if track >= self.geometry.surfaces:
                track = 0
                self.dc = self.dc + 1 & RPDC_MASK
                if self.dc >= self.geometry.cylinders:
                    self.last_sector = True
                else:
                    self.cylinder = self.dc
        self.da = track << RPDA_TRACK_SHIFT | sector

    def seek_delay(self, target: int) -> int:
        """Nothing moves when the heads are already there. RSX-11D depends on that:
        it gives the drive another command soon after such a seek."""
        distance = abs(target - self.cylinder)
        return SEEK_BASE_CYCLES + distance * SEEK_PER_CYL_CYCLES if distance else 0

    # -- pack ----------------------------------------------------------------------
    def read_sector(self) -> bytes:
        assert self.image is not None
        self.sectors_read += 1
        return self.image.read_sector(self.block())

    def write_sector(self, payload: bytes) -> None:
        assert self.image is not None
        self.sectors_written += 1
        self.image.write_sector(self.block(), payload)
        self.image.flush()

    # -- registers -----------------------------------------------------------------
    def read_register(self, reg: int, unit: int) -> int:
        """A drive register other than RHCS1 and RPAS."""
        return {
            RPDA: self.da, RPDS: self.status, RPER1: self.er1, RPMR: self.maintenance,
            RPDT: TYPE_CODES[self.kind], RPSN: 0o20 | unit + 1, RPOF: self.offset, RPDC: self.dc,
            RPCC: self.cylinder if self.kind in RP_REGISTER_SET else ~self.holding & 0o177777,
        }.get(reg, 0)

    def write_register(self, reg: int, value: int) -> None:
        self.holding = value
        if reg == RPDA:
            self.da = value & RPDA_MASK
        elif reg == RPDC:
            self.dc = value & RPDC_MASK
        elif reg == RPOF:
            self.offset = value & RPOF_MASK
        elif reg == RPMR:
            self.maintenance = value

    # -- snapshot --------------------------------------------------------------------
    def serialize(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in _DRIVE_STATE} | {
            "transferring": self.transferring,
            "image_path": self.image.path if self.image else None}

    def deserialize(self, state: dict[str, Any]) -> None:
        for name in (*_DRIVE_STATE, "transferring"):
            if name not in state:
                raise ValueError(f"RP drive snapshot missing {name!r}")
            setattr(self, name, state[name])


class RH70(MassbusController):
    """The controller at 176700 with its disk drives."""

    window_size = RH70_WINDOW
    name = "RH70"
    vector = VECTOR_RP
    bae_offset = RHBAE

    def __init__(self, clock: SystemClock, dma: DMAHost, *drives: RPDrive,
                 base: int = RH70_BASE) -> None:
        if len(drives) > MAX_DRIVES:
            raise ValueError(f"the RH70 takes at most {MAX_DRIVES} drives")
        self.drives = (*drives, *(RPDrive() for _ in range(MAX_DRIVES - len(drives))))
        super().__init__(clock, dma, base)

    @property
    def _drive(self) -> RPDrive:
        """The drive selected in RHCS2."""
        return self.drives[self.cs2 & CS2_UNIT_MASK]

    def _reset_drives(self) -> None:
        self._unit = 0                   # drive that is transferring
        for drive in self.drives:
            drive.reset()

    def _unit_exists(self, unit: int) -> bool:
        return unit < MAX_DRIVES

    def _attention_summary(self) -> int:
        return sum(1 << unit for unit, drive in enumerate(self.drives) if drive.attention)

    def _clear_attention(self, mask: int) -> None:
        for unit, drive in enumerate(self.drives):
            if mask >> unit & 1:
                drive.attention = False

    def _drive_cs1(self) -> int:
        return self._drive.function << CS1_FNC_SHIFT

    def _read_drive(self, reg: int) -> int:
        if reg == RPLA:                  # the disk turns: some sector is under the heads
            return self._clock.cycle // SEARCH_CYCLES % self._drive.geometry.sectors << 6
        return self._drive.read_register(reg, self.cs2 & CS2_UNIT_MASK)

    def _write_drive(self, reg: int, value: int) -> None:
        if self._drive.busy:
            self._drive.set_error(ER1_RMR)
        else:
            self._drive.write_register(reg, value)

    # -- commands ------------------------------------------------------------------------
    def _command(self, function: int, go: bool) -> bool:
        drive = self._drive
        if drive.busy:
            drive.set_error(ER1_RMR)
            return False
        drive.function = function
        if not go:
            return False
        if function in _TRANSFERS:
            self._unit = self.cs2 & CS2_UNIT_MASK
        return self._start(drive, function)

    def _start(self, drive: RPDrive, function: int) -> bool:
        """Give a drive a command. False if it refuses, with its attention set."""
        drive.attention = False
        _log.debug("RP function %o, cylinder %d, address %o", function, drive.dc, drive.da)
        if drive.er1 and function != FNC_DRIVE_CLEAR:
            drive.set_error(ER1_ILF)
            return False
        if function == FNC_DRIVE_CLEAR:
            drive.er1 = 0
        elif function in (FNC_PRESET, FNC_PACK_ACK):
            if function == FNC_PRESET:
                drive.dc = drive.da = drive.offset = 0
            drive.volume_valid = drive.loaded
        elif function in _MOVES or function in _TRANSFERS:
            return self._move_heads(drive, function)
        elif function not in (FNC_NOP, FNC_RELEASE):
            drive.set_error(ER1_ILF)
            return False
        return True

    def _move_heads(self, drive: RPDrive, function: int) -> bool:
        """Start the head movement that a command needs, or refuse it."""
        target = drive.cylinder if function in (FNC_OFFSET, FNC_RETURN) \
            else 0 if function in (FNC_RECALIBRATE, FNC_UNLOAD) else drive.dc
        if not drive.loaded:
            drive.set_error(ER1_UNS)
            return False
        if function not in (FNC_OFFSET, FNC_RETURN) and not drive.address_valid(target):
            drive.set_error(ER1_IAE)
            return False
        drive.last_sector = False
        drive.transferring = function in _TRANSFERS
        delay = SEARCH_CYCLES + drive.seek_delay(target)
        drive.cylinder = target
        drive.busy_until = self._clock.cycle + delay
        self._clock.schedule(delay, self._heads_arrived)
        return True

    def _heads_arrived(self) -> None:
        """Clock event: some drive has finished moving its heads."""
        for drive in self.drives:
            if drive.busy_until is None or drive.busy_until > self._clock.cycle:
                continue
            drive.busy_until = None
            if drive.transferring:
                if drive.function == FNC_WRITE_HEADER:
                    self._end_transfer()
                else:
                    self._load_sector(drive)
                continue
            if drive.function == FNC_OFFSET:
                drive.offset_mode = True
            elif drive.function == FNC_RETURN:
                drive.offset_mode = False
            elif drive.function == FNC_UNLOAD:
                drive.volume_valid = False
            drive.attention = True

    # -- data transfer ----------------------------------------------------------------------
    def _load_sector(self, drive: RPDrive) -> None:
        """Move the words of one sector. A partly written one ends in zeros."""
        if drive.function == FNC_WRITE:
            self._move(bytearray(RP_SECTOR), FROM_MEMORY)
        else:
            self._move(bytearray(drive.read_sector()),
                       COMPARE if drive.function == FNC_WRITE_CHECK else TO_MEMORY)

    def _buffer_done(self, stop: bool) -> None:
        drive = self.drives[self._unit]
        if drive.function == FNC_WRITE:
            drive.write_sector(bytes(self._buffer))
        drive.next_sector()
        if stop:
            self._end_transfer()
        elif drive.last_sector:
            drive.set_error(ER1_AOE)
            self._end_transfer()
        else:
            self._load_sector(drive)

    def _end_transfer(self) -> None:
        self._finish(error=self.drives[self._unit].er1 != 0)

    def _finish(self, error: bool = False) -> None:
        self.drives[self._unit].transferring = False
        super()._finish(error)

    # -- snapshot contract (§15) ------------------------------------------------------------------
    def serialize(self) -> dict[str, Any]:
        return super().serialize() | {
            "unit": self._unit, "drives": [drive.serialize() for drive in self.drives]}

    def deserialize(self, state: dict[str, Any]) -> None:
        super().deserialize(state)
        for key in ("unit", "drives"):
            if key not in state:
                raise ValueError(f"RH70 snapshot missing {key!r}")
        self._unit = state["unit"]
        for drive, saved in zip(self.drives, state["drives"], strict=True):
            drive.deserialize(saved)
