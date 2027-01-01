# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
TU45 magnetic tapes on the 11/70's RH70 Massbus controller, behind a TM02
formatter. Register layout and bits: bus/massbus.py. The controller: rh70.py.

The formatter carries out one command at a time for the drive selected in TUTC,
except that a rewinding drive needs it no longer. The end of a command without
data, the end of a rewind and every error raise the attention bit.

Up to 8 drives. Behaviour follows SIMH pdp11_tu.c. The vector, 224, is also that
of the TM11, so a machine has one or the other.
"""

from __future__ import annotations

import logging
from typing import Any

from pdp11.bus.abstract_bus import DMAHost
from pdp11.bus.massbus import (
    CS1_FNC_SHIFT,
    CS1_GO,
    DS_ATA,
    DS_ERR,
    DS_MOL,
    DS_PIP,
    DT_TAPE_NONE,
    DT_TAPE_TU45,
    FNC_CHECK_FORWARD,
    FNC_CHECK_REVERSE,
    FNC_DRIVE_CLEAR,
    FNC_ERASE,
    FNC_NOP,
    FNC_PRESET,
    FNC_READ_FORWARD,
    FNC_READ_REVERSE,
    FNC_REWIND,
    FNC_SPACE_FORWARD,
    FNC_SPACE_REVERSE,
    FNC_UNLOAD,
    FNC_WRITE,
    FNC_WRITE_MARK,
    FS_BOT,
    FS_FPR,
    FS_ID,
    FS_PE,
    FS_RDY,
    FS_SSC,
    FS_TMK,
    FS_WRL,
    TC_1600,
    TC_CORE_DUMP,
    TC_DENSITY_SHIFT,
    TC_DRIVE_MASK,
    TC_FCS,
    TC_FORMAT_SHIFT,
    TC_PRESET,
    TC_RW,
    TC_SAC,
    TC_STANDARD,
    TU_BASE,
    TU_WINDOW,
    TUBAE,
    TUDT,
    TUER,
    TUER_FCE,
    TUER_FER,
    TUER_ILF,
    TUER_NXF,
    TUER_OPI,
    TUER_RMR,
    TUER_UNS,
    TUFC,
    TUFS,
    TUMR,
    TUSN,
    TUTC,
    VECTOR_TU,
)
from pdp11.devices.rh70 import COMPARE, FROM_MEMORY, TO_MEMORY, MassbusController
from pdp11.devices.tm11 import RECORD_CYCLES, REWIND_CYCLES
from pdp11.disk_images.container import TapImage
from pdp11.system_clock import SystemClock

_log = logging.getLogger(__name__)

MAX_DRIVES = 8
_REVERSE = (FNC_SPACE_REVERSE, FNC_CHECK_REVERSE, FNC_READ_REVERSE)
_WRITES = (FNC_WRITE, FNC_WRITE_MARK, FNC_ERASE)
_CHECKS = (FNC_CHECK_FORWARD, FNC_CHECK_REVERSE)
_READS = (FNC_READ_FORWARD, FNC_READ_REVERSE, *_CHECKS)
_SPACING = (FNC_SPACE_FORWARD, FNC_SPACE_REVERSE)


class TapeDrive:
    """One TU45 and the tape on it."""

    def __init__(self, tape: TapImage | None = None) -> None:
        self.tape = tape
        self.density = 0                     # set by the first command
        self.rewound_at: int | None = None   # clock cycle at which a rewind ends

    def serialize(self) -> dict[str, Any]:
        return {"density": self.density, "rewound_at": self.rewound_at,
                "tape_path": self.tape.path if self.tape else None,
                "tape_pos": self.tape.pos if self.tape else 0}

    def deserialize(self, state: dict[str, Any]) -> None:
        for key in ("density", "rewound_at", "tape_path", "tape_pos"):
            if key not in state:
                raise ValueError(f"tape drive snapshot missing {key!r}")
        self.density = state["density"]
        self.rewound_at = state["rewound_at"]
        if state["tape_path"] is None:
            self.tape = None                 # it was unloaded
        elif self.tape is not None:
            self.tape.pos = state["tape_pos"]


class TU45(MassbusController):
    """The controller at 172440, the formatter and its drives."""

    window_size = TU_WINDOW
    name = "TU45"
    vector = VECTOR_TU
    bae_offset = TUBAE

    def __init__(self, clock: SystemClock, dma: DMAHost, *tapes: TapImage,
                 base: int = TU_BASE) -> None:
        if len(tapes) > MAX_DRIVES:
            raise ValueError(f"the TM02 takes at most {MAX_DRIVES} tape drives")
        self.drives = tuple(TapeDrive(tape) for tape in tapes) or (TapeDrive(),)
        self.tape_control = 0
        super().__init__(clock, dma, base)

    def _reset_drives(self) -> None:
        self.function = 0
        self.go = False                      # a command is running
        self.frame_count = 0
        self.error = 0
        self.maintenance = 0
        self.tape_control &= ~TC_FCS
        self.flags = 0                       # TUFS bits that stay until cleared
        for drive in self.drives:
            drive.rewound_at = None

    # -- registers ---------------------------------------------------------------------
    def _unit_exists(self, unit: int) -> bool:
        return unit == 0                     # there is one formatter

    @property
    def _drive(self) -> TapeDrive | None:
        """The tape drive selected in TUTC."""
        number = self.tape_control & TC_DRIVE_MASK
        return self.drives[number] if number < len(self.drives) else None

    @property
    def tape(self) -> TapImage | None:
        """The tape on the selected drive."""
        return self._drive.tape if self._drive else None

    @property
    def status(self) -> int:
        """TUFS."""
        value = FS_FPR | self.flags | (DS_ERR if self.error else 0)
        rewinding = self._drive is not None and self._drive.rewound_at is not None
        busy = rewinding or self.go
        if not busy:
            value |= FS_RDY
        if self._drive is not None and self.tape is not None:
            value |= DS_MOL
            if rewinding or self.go and self.function in _SPACING:
                value |= DS_PIP
            if self._drive.density == TC_1600:
                value |= FS_PE
            if not self.tape.writable:
                value |= FS_WRL
            if self.tape.bot and not busy:
                value |= FS_BOT
        return value

    def _attention_summary(self) -> int:
        return 1 if self.flags & DS_ATA else 0

    def _clear_attention(self, mask: int) -> None:
        if mask & 1:
            self.flags &= ~DS_ATA

    def _drive_cs1(self) -> int:
        return self.function << CS1_FNC_SHIFT | (CS1_GO if self.go else 0)

    def _read_drive(self, reg: int) -> int:
        number = self.tape_control & TC_DRIVE_MASK
        return {
            TUFC: self.frame_count, TUFS: self.status, TUER: self.error, TUMR: self.maintenance,
            TUDT: DT_TAPE_TU45 if self._drive else DT_TAPE_NONE,
            TUSN: 0o40 | number + 1 if self._drive else 0, TUTC: self.tape_control,
        }.get(reg, 0)

    def _write_drive(self, reg: int, value: int) -> None:
        if reg == TUMR:
            self.maintenance = value
        elif self.go:
            self._set_error(TUER_RMR)
        elif reg == TUFC:
            self.frame_count = value
            self.tape_control |= TC_FCS
        elif reg == TUTC:
            self.tape_control = self.tape_control & ~TC_RW | value & TC_RW | TC_SAC

    def _set_error(self, bit: int) -> None:
        self.error |= bit
        self.flags |= DS_ATA

    # -- commands ------------------------------------------------------------------------
    def _command(self, function: int, go: bool) -> bool:
        if self.go:
            self._set_error(TUER_RMR)
            return False
        self.function = function
        if not go:
            return False
        _log.debug("TU45 function %o, frame count %o, control %o", function, self.frame_count,
                   self.tape_control)
        drive = self._drive
        rewinding = drive is not None and drive.rewound_at is not None
        error = TUER_ILF if function != FNC_DRIVE_CLEAR and (self.error or rewinding) \
            else self._refusal(function)
        if error:
            self._set_error(error)
            return False
        self.flags &= ~DS_ATA
        self.tape_control &= ~TC_SAC
        if function == FNC_DRIVE_CLEAR:
            self.error = 0
            self.tape_control &= ~TC_FCS
            self.flags &= ~(FS_SSC | FS_ID)
            if drive is not None:
                drive.rewound_at = None
        elif function == FNC_PRESET:
            self.tape_control = TC_PRESET
            self.flags &= ~FS_TMK
            self.drives[0].rewound_at = None
            if self.drives[0].tape is not None:
                self.drives[0].tape.rewind()
        elif function in (FNC_REWIND, FNC_UNLOAD):
            assert drive is not None
            self.flags &= ~FS_TMK
            if function == FNC_UNLOAD:
                drive.tape = None
            drive.rewound_at = self._clock.cycle + REWIND_CYCLES
            self._clock.schedule(REWIND_CYCLES, self._rewound)
        elif function != FNC_NOP:
            assert drive is not None
            self.flags &= ~(FS_TMK | FS_ID)
            if function not in _SPACING and not drive.density:
                drive.density = self.tape_control >> TC_DENSITY_SHIFT & 7
            self.go = True
            self._clock.schedule(RECORD_CYCLES, self._record_ready)
        return True

    def _refusal(self, function: int) -> int:
        """TUER bit that says why the selected drive cannot carry this out, or 0."""
        if function in (FNC_NOP, FNC_DRIVE_CLEAR, FNC_PRESET):
            return 0
        if function not in (FNC_REWIND, FNC_UNLOAD, *_SPACING, *_WRITES, *_READS):
            return TUER_ILF
        if self.tape is None:
            return TUER_UNS
        counted = function in _SPACING or function == FNC_WRITE
        if counted and not self.tape_control & TC_FCS \
                or function in _REVERSE and self.tape.bot \
                or function in _WRITES and not self.tape.writable:
            return TUER_NXF
        tape_format = self.tape_control >> TC_FORMAT_SHIFT & 0o17
        if function in (*_WRITES, *_READS) and tape_format not in (TC_STANDARD, TC_CORE_DUMP):
            return TUER_FER
        return 0

    def _rewound(self) -> None:
        """Clock event: some drive has finished rewinding."""
        for drive in self.drives:
            if drive.rewound_at is None or drive.rewound_at > self._clock.cycle:
                continue
            drive.rewound_at = None
            if drive.tape is not None:
                drive.tape.rewind()
            self.flags |= DS_ATA | FS_SSC

    def _record_ready(self) -> None:
        """Clock event: the tape has come up to speed, or passed one record."""
        assert self.tape is not None
        if self.function in _SPACING:
            self._space()
        elif self.function == FNC_WRITE:
            words = 0o200000 - self.wc
            frames = 0o200000 - self.frame_count
            self._move(bytearray(2 * min(words, -(-frames // self._frames_per_word))),
                       FROM_MEMORY)
        elif self.function in _READS:
            self._read()
        else:
            if self.function == FNC_WRITE_MARK:
                self.tape.write_mark()
            self._end_command()

    def _next_record(self) -> bytes | None | int:
        """Pass one record; None: a tape mark, -1: the end of what is on the tape."""
        assert self.tape is not None
        record = self.tape.space_back() if self.function in _REVERSE else self.tape.read_record()
        if record is None:
            self.flags |= FS_TMK
        return record

    def _space(self) -> None:
        record = self._next_record()
        self.frame_count = self.frame_count + 1 & 0o177777
        if isinstance(record, bytes) and self.frame_count:
            self._clock.schedule(RECORD_CYCLES, self._record_ready)
            return
        if record == -1 and self.function == FNC_SPACE_FORWARD:
            self._set_error(TUER_OPI)
        if self.frame_count:
            self._set_error(TUER_FCE)
        else:
            self.tape_control &= ~TC_FCS
        self._end_command()

    def _end_command(self) -> None:
        """End a command that moves no data."""
        self.go = False
        self.flags |= DS_ATA

    # -- data transfer ----------------------------------------------------------------------
    @property
    def _frames_per_word(self) -> int:
        return 4 if self.tape_control >> TC_FORMAT_SHIFT & 0o17 == TC_CORE_DUMP else 2

    def _read(self) -> None:
        assert self._drive is not None and self.tape is not None
        self.frame_count = 0
        if self._drive.density == TC_1600 and self.tape.bot:
            self.flags |= FS_ID
        record = self._next_record()
        if not isinstance(record, bytes) or not record:
            self._set_error(TUER_FCE if record is None else TUER_OPI)
            self._finish(error=record is not None)
            return
        self.frame_count = len(record) & 0o177777
        if self.function in _REVERSE:
            record = record[::-1]
        if self._frames_per_word == 4:
            record += bytes(-len(record) % 4)
            data = bytearray(low & 0o17 | (high & 0o17) << 4
                             for low, high in zip(record[::2], record[1::2], strict=True))
        else:
            data = bytearray(record + bytes(len(record) & 1))
        if 2 * (0o200000 - self.wc) > len(data):
            self._set_error(TUER_FCE)
        self._move(data, COMPARE if self.function in _CHECKS else TO_MEMORY)

    def _buffer_done(self, stop: bool) -> None:
        if self.function == FNC_WRITE:
            data = self._buffer[:2 * self._position]
            if self._frames_per_word == 4:
                data = bytearray(half for byte in data for half in (byte & 0o17, byte >> 4))
            record = bytes(data[:0o200000 - self.frame_count])
            assert self.tape is not None
            self.tape.write_record(record)
            self.frame_count = self.frame_count + len(record) & 0o177777
            if not self.frame_count:
                self.tape_control &= ~TC_FCS
        self._finish()

    def _finish(self, error: bool = False) -> None:
        self.go = False
        super()._finish(error)

    # -- snapshot contract (§15) ------------------------------------------------------------------
    _FORMATTER_STATE = ("function", "go", "frame_count", "error", "maintenance", "tape_control",
                        "flags")

    def serialize(self) -> dict[str, Any]:
        return super().serialize() | {
            name: getattr(self, name) for name in self._FORMATTER_STATE} | {
            "drives": [drive.serialize() for drive in self.drives]}

    def deserialize(self, state: dict[str, Any]) -> None:
        super().deserialize(state)
        for key in (*self._FORMATTER_STATE, "drives"):
            if key not in state:
                raise ValueError(f"TU45 snapshot missing {key!r}")
        if len(state["drives"]) != len(self.drives):
            raise ValueError(f"the snapshot has {len(state['drives'])} TU45 drives, "
                             f"this machine {len(self.drives)}")
        for name in self._FORMATTER_STATE:
            setattr(self, name, state[name])
        for drive, saved in zip(self.drives, state["drives"], strict=True):
            drive.deserialize(saved)
