"""
RP04/RP06/RP07 and RM03/RM05 disks on the 11/70's RH70 Massbus controller (spec §7).
Register layout and bits: bus/massbus.py.

Each drive has its own registers and carries out seeks by itself, so several can
be positioning at once. A drive that finishes a seek, or finds an error, raises
its attention bit (RPAS). The controller performs one data transfer at a time:
the drive first moves its heads to RPDC (an implied seek), then the controller
moves one word per stolen bus cycle. RPDA and RPDC step on across tracks and
cylinders and point past the last sector afterwards.

Interrupts, vector 254 at BR5: when a transfer ends, when IE and DONE are written
together, and while an attention or error is up with DONE and IE set. Taking the
interrupt clears IE.

Up to 8 drives. Behaviour follows SIMH pdp11_rh.c and pdp11_rp.c. Not modelled:
write protection, ECC, sector headers (READ HEADER returns data, WRITE HEADER
does nothing).
"""

from __future__ import annotations

import logging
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
    RHBA,
    RHBAE,
    RHCS1,
    RHCS2,
    RHCS3,
    RHDB,
    RHWC,
    RPAS,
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
from pdp11.disk_images.container import RP_GEOMETRY, RP_SECTOR, RawDiskImage
from pdp11.system_clock import SystemClock

_log = logging.getLogger(__name__)

MAX_DRIVES = 8
WORDS_PER_SECTOR = RP_SECTOR // 2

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


class RH70(BusDevice):
    """The controller: register window, one data transfer at a time, interrupts."""

    window_size = RH70_WINDOW
    name = "RH70"

    def __init__(self, clock: SystemClock, dma: DMAHost, *drives: RPDrive,
                 base: int = RH70_BASE) -> None:
        if len(drives) > MAX_DRIVES:
            raise ValueError(f"the RH70 takes at most {MAX_DRIVES} drives")
        self._clock = clock
        self._dma = dma                  # massbus_host: 22-bit physical addresses
        self.base = base
        self.drives = drives
        self._clear()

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
        self._unit = 0                   # drive that is transferring
        self._active = False             # words are moving
        self._buffer = bytearray(RP_SECTOR)
        self._position = 0               # words done in the current sector

    def reset(self) -> None:
        self._clock.cancel_owned_by(self)
        self._clear()
        for drive in self.drives:
            drive.reset()

    # -- registers ---------------------------------------------------------------------
    def _selected(self) -> RPDrive | None:
        """The drive selected in RHCS2; a missing one is an error."""
        unit = self.cs2 & CS2_UNIT_MASK
        if unit < len(self.drives):
            return self.drives[unit]
        self.cs2 |= CS2_NED
        return None

    @property
    def special_condition(self) -> bool:
        return (self.transfer_error or bool(self.cs2 & CS2_ERR)
                or any(drive.attention for drive in self.drives))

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
        if reg == RHBAE:
            return self.ba >> 16
        if reg == RHCS3:
            return self.cs3 | (CS1_IE if self.ie else 0)
        drive = self._selected()
        if reg == RHCS1:
            value = self.ba >> 16 << CS1_UAE_SHIFT & CS1_UAE_MASK
            if drive is not None:
                value |= drive.function << CS1_FNC_SHIFT | CS1_DVA
            for flag, bit in ((self.ie, CS1_IE), (self.done, CS1_DONE),
                              (self.transfer_error or self.cs2 & CS2_ERR, CS1_TRE),
                              (self.special_condition, CS1_SC)):
                if flag:
                    value |= bit
            return value
        if reg == RPAS:
            return sum(1 << unit for unit, d in enumerate(self.drives) if d.attention)
        if drive is None:
            return 0
        if reg == RPLA:                  # the disk turns: some sector is under the heads
            return self._clock.cycle // SEARCH_CYCLES % drive.geometry.sectors << 6
        return drive.read_register(reg, self.cs2 & CS2_UNIT_MASK)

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
        elif reg == RHBAE:
            if low:
                self.ba = self.ba & 0o177777 | (value & 0o77) << 16
        elif reg == RHCS3:
            if low:
                self.cs3 = self.cs3 & ~CS3_RW | value & CS3_RW & ~CS1_IE
                self.ie = bool(value & CS1_IE)
        elif reg == RPAS:
            for unit, drive in enumerate(self.drives):
                if value >> unit & 1:
                    drive.attention = False
        else:                            # drives do not see that it is a byte write
            selected = self._selected()
            if selected is not None and selected.busy:
                selected.set_error(ER1_RMR)
            elif selected is not None:
                selected.write_register(reg, value)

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
        is_transfer = bool(value & CS1_GO) and function >= FNC_WRITE_CHECK
        if is_transfer and not self.done:
            self.cs2 |= CS2_PGE
            return
        drive = self._selected()
        if drive is None:
            return
        if drive.busy:
            drive.set_error(ER1_RMR)
            return
        drive.function = function
        if value & CS1_GO and self._start(drive, function) and is_transfer:
            self._clear_errors()
            self.done = False
            self._unit = self.cs2 & CS2_UNIT_MASK

    def _clear_errors(self) -> None:
        self.transfer_error = False
        self.cs2 &= ~CS2_ERR
        self.cs3 &= ~CS3_ERR

    # -- commands ------------------------------------------------------------------------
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
                    self._finish()
                else:
                    self._load_sector(drive)
                    self._active = True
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
        """Fill the sector buffer. A partly written sector ends in zeros."""
        self._buffer = bytearray(RP_SECTOR) if drive.function == FNC_WRITE \
            else bytearray(drive.read_sector())
        self._position = 0

    def dma_request(self) -> bool:
        return self._active

    def tick(self) -> None:
        """Move one word: one stolen bus cycle."""
        if not self._active:
            return
        drive = self.drives[self._unit]
        at = 2 * self._position
        try:
            if drive.function in (FNC_READ, FNC_READ_HEADER):
                self._dma.write_word(self.ba, self._buffer[at] | self._buffer[at + 1] << 8)
            else:
                self.db = self._dma.read_word(self.ba)
                if drive.function == FNC_WRITE:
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
        if stop or self._position == WORDS_PER_SECTOR:
            if drive.function == FNC_WRITE:
                drive.write_sector(bytes(self._buffer))
            drive.next_sector()
            if stop:
                self._finish()
            elif drive.last_sector:
                drive.set_error(ER1_AOE)
                self._finish()
            else:
                self._load_sector(drive)

    def _finish(self) -> None:
        """End the data transfer; errors noted so far become a transfer error."""
        drive = self.drives[self._unit]
        drive.transferring = False
        self._active = False
        self.transfer_error = bool(self.cs2 & CS2_ERR or drive.er1)
        self.done = True
        self.interrupt = self.ie

    # -- interrupts ---------------------------------------------------------------------------
    def interrupt_pending(self) -> tuple[int, int] | None:
        if self.interrupt or self.ie and self.done and self.special_condition:
            return VECTOR_RP, BR_LEVEL
        return None

    def interrupt_acknowledged(self, vector: int) -> None:
        """Clearing IE drops the request, so the next one is always a new one."""
        self.ie = False
        self.interrupt = False

    # -- snapshot contract (§15) ------------------------------------------------------------------
    _STATE = ("base", "ie", "done", "transfer_error", "wc", "ba", "cs2", "cs3", "db", "interrupt",
              "_unit", "_active", "_position")

    def serialize(self) -> dict[str, Any]:
        return {name.lstrip("_"): getattr(self, name) for name in self._STATE} | {
            "buffer": bytes(self._buffer).hex(),
            "drives": [drive.serialize() for drive in self.drives]}

    def deserialize(self, state: dict[str, Any]) -> None:
        """The disk images themselves are attached by the caller (main.py)."""
        for key in (*(name.lstrip("_") for name in self._STATE), "buffer", "drives"):
            if key not in state:
                raise ValueError(f"RH70 snapshot missing {key!r}")
        if len(state["drives"]) != len(self.drives):
            raise ValueError(f"the snapshot has {len(state['drives'])} RP drives, "
                             f"this machine {len(self.drives)}")
        for name in self._STATE:
            setattr(self, name, state[name.lstrip("_")])
        self._buffer = bytearray(bytes.fromhex(state["buffer"]))
        for drive, saved in zip(self.drives, state["drives"], strict=True):
            drive.deserialize(saved)
