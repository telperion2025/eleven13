# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
Direct disk and tape bootstrap (`--boot`).

A DEC boot PROM reads the first block of a disk into memory at 000000 and
jumps to it with the unit number in R0 and the controller CSR in R1. This
module does the same from the host side, so an operating system can be booted
without a PROM image. Everything after the first block runs on the emulated
CPU and devices. Use --bootrom to run a real PROM instead.
"""

from __future__ import annotations

import logging

from pdp11.board import SystemBoard
from pdp11.bus.massbus import TC_PRESET
from pdp11.cpu.registers import Reg
from pdp11.devices.rh70_rp import RH70
from pdp11.devices.rh70_tu import TU45
from pdp11.devices.rk11_rk05 import RK11
from pdp11.devices.rl11 import RL11
from pdp11.devices.rx11 import RX11
from pdp11.devices.tm11 import TM11
from pdp11.disk_images.container import RX01_SECTORS_PER_TRACK, RawDiskImage

_log = logging.getLogger(__name__)

BOOT_DEVICES = ("rx", "rk", "rl", "rp", "mt", "mm")
BOOT_STACK = 0o2000          # initial SP: above the boot block, below nothing it needs
BOOT_BYTES = 512


def _find(board: SystemBoard, device: str) -> tuple[RawDiskImage | None, int, int]:
    """(image, first sector, CSR address) of the named boot device."""
    for dev in board.devices:
        if device == "rx" and isinstance(dev, RX11):
            return dev.images[0], RX01_SECTORS_PER_TRACK, dev.base   # track 1, sector 1
        if device == "rk" and isinstance(dev, RK11):
            return dev.drives[0].image, 0, dev.base + 0o12     # R1 -> RKDA, as the ROM leaves it
        if device == "rl" and isinstance(dev, RL11):
            return dev.drives[0].image, 0, dev.base
        if device == "rp" and isinstance(dev, RH70) and dev.drives:
            dev.drives[0].volume_valid = True                    # the PROM presets the drive
            return dev.drives[0].image, 0, dev.base
    return None, 0, 0


def _read_boot_block(board: SystemBoard, device: str) -> tuple[bytes, int, str] | None:
    """(boot block, CSR address, image path) of the boot device, or None when
    nothing is attached there."""
    if device in ("mt", "mm"):
        for dev in board.devices:
            if isinstance(dev, TM11 if device == "mt" else TU45) and dev.tape is not None:
                # DEC tapes start with a label; the boot block is the second record
                dev.tape.rewind()
                dev.tape.read_record()
                record = dev.tape.read_record()
                if not isinstance(record, bytes):
                    raise ValueError(f"--boot {device}: {dev.tape.path} has no boot block")
                if isinstance(dev, TU45):
                    dev.tape_control = TC_PRESET
                    return record[:BOOT_BYTES], dev.base, dev.tape.path
                return record[:BOOT_BYTES], dev.base + 2, dev.tape.path
        return None
    image, sector, csr = _find(board, device)
    if image is None:
        return None
    # The RX01 PROM reads one 128-byte sector, the others a full 512-byte block.
    count = 1 if device == "rx" else BOOT_BYTES // image.sector_size
    data = b"".join(image.read_sector(sector + i) for i in range(count))
    return data, csr, image.path


def boot_from(board: SystemBoard, device: str) -> None:
    """Load the boot block of `device` and point the CPU at it. Raises
    ValueError (user-facing) when no disk or tape is attached there."""
    found = _read_boot_block(board, device)
    if found is None:
        raise ValueError(f"--boot {device}: no {device.upper()} "
                         f"{'tape' if device in ('mt', 'mm') else 'disk'} image is attached")
    data, csr, path = found
    for addr in range(0, len(data) & ~1, 2):
        board.ram.write_word(addr, data[addr] | (data[addr + 1] << 8))
    state = board.cpu.state
    state.R[Reg.R0] = 0
    state.R[Reg.R1] = csr
    state.R[Reg.SP] = BOOT_STACK
    state.R[Reg.PC] = 0
    state.psw.value = 0
    _log.info("booting from %s", path)
