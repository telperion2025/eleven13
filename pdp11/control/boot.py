"""
Direct disk bootstrap (`--boot`).

A DEC boot PROM reads the first block of a disk into memory at 000000 and
jumps to it with the unit number in R0 and the controller CSR in R1. This
module does the same from the host side, so an operating system can be booted
without a PROM image. Everything after the first block runs on the emulated
CPU and devices. Use --bootrom to run a real PROM instead.
"""

from __future__ import annotations

import logging

from pdp11.board import SystemBoard
from pdp11.cpu.registers import Reg
from pdp11.devices.rh70_rp import RH70
from pdp11.devices.rk11_rk05 import RK11
from pdp11.devices.rl11 import RL11
from pdp11.devices.rx11 import RX11
from pdp11.disk_images.container import RX01_SECTORS_PER_TRACK, RawDiskImage

_log = logging.getLogger(__name__)

BOOT_DEVICES = ("rx", "rk", "rl", "rp")
BOOT_STACK = 0o2000          # initial SP: above the boot block, below nothing it needs
BOOT_BYTES = 512


def _find(board: SystemBoard, device: str) -> tuple[RawDiskImage | None, int, int]:
    """(image, first sector, CSR address) of the named boot device."""
    for dev in board.devices:
        if device == "rx" and isinstance(dev, RX11):
            return dev.image, RX01_SECTORS_PER_TRACK, dev.base   # track 1, sector 1
        if device == "rk" and isinstance(dev, RK11):
            return dev.drive.image, 0, dev.base + 0o12           # R1 -> RKDA, as the ROM leaves it
        if device == "rl" and isinstance(dev, RL11):
            return dev.drive.image, 0, dev.base
        if device == "rp" and isinstance(dev, RH70):
            return dev.drive.image, 0, dev.base
    return None, 0, 0


def boot_from(board: SystemBoard, device: str) -> None:
    """Load the boot block of `device` and point the CPU at it. Raises
    ValueError (user-facing) when no disk is attached there."""
    image, sector, csr = _find(board, device)
    if image is None:
        raise ValueError(f"--boot {device}: no {device.upper()} disk image is attached")
    # The RX01 PROM reads one 128-byte sector, the others a full 512-byte block.
    count = 1 if device == "rx" else BOOT_BYTES // image.sector_size
    data = b"".join(image.read_sector(sector + i) for i in range(count))
    for addr in range(0, len(data), 2):
        board.ram.write_word(addr, data[addr] | (data[addr + 1] << 8))
    state = board.cpu.state
    state.R[Reg.R0] = 0
    state.R[Reg.R1] = csr
    state.R[Reg.SP] = BOOT_STACK
    state.R[Reg.PC] = 0
    state.psw.value = 0
    _log.info("booting from %s", image.path)
