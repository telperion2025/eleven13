# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
Emulator entry point and CLI.

Responsibilities (ONLY these, per §4.2 — main.py is a thin shell):
    1. parse CLI arguments,
    2. look up the MachineProfile,
    3. assemble the machine (clock, memory bus, io_page, devices, CPU),
    4. hand control to the run loop,
    5. apply real-time throttling HERE, never inside the machine.

Sample:
    eleven13 --machine 11/20 --debug          # console script (pyproject entry point)
    python -m pdp11.main --machine 11/20 --debug  # module form, same effect

M2: real assembly — SystemBoard + console DL11 + boot ROM (§13) + ODT shell
on HALT (§9). Wall-clock throttling lives only in run() below (§19.6).
M3: KW11-L line clock and RK11/RK05 with --disk containers (§16) attach
through the same registry.
M4: 11/03 Q-Bus arbiter (bus/qbus.py), DZ11 at 160100, RX11/RX01 at 177170;
--disk dispatches by container size (RK05 -> RK11, RX01 -> RX11, §11.2/§11.3).
M5: 11/70 Massbus — RH70 at 176700 with an RP06/RP07 drive (devices/
rh70_rp.py); --disk dispatches RP06/RP07-sized containers to the RH70 (§16).
DMA devices get board.dma_host (Unibus map applied on the 11/70) and the
RH70 gets board.massbus_host (22-bit physical direct, §6.1).
M7: --console selects the terminal. vt100, vt52 and 4010 are windows (session.py),
which run this program again with --console raw, as the computer on their line; odt
and la36 are text on standard input and output. --debug runs the extended debugger
(control/debugger.py, §9) which supervises RUN (breakpoints/watchpoints) and owns the
HALT shell.
M8: --save/--restore are the §15 session snapshot CLI (control/snapshot.py);
--powerfail/--powerrestore inject the vector-000024 sequence (§5.5) at the
given bus cycles; --maxspeed is the explicit no-throttle spelling of the
default (§14).
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import logging
import sys
import time
from collections.abc import Callable
from typing import Any

from pdp11.board import SystemBoard
from pdp11.bus.abstract_bus import BusDevice
from pdp11.bus.massbus import RH70_BASE, TU_BASE
from pdp11.config.profiles import PROFILES, BusType, MachineProfile
from pdp11.control.boot import BOOT_DEVICES, boot_from
from pdp11.control.debugger import Debugger, crash_dump
from pdp11.control.front_panel import ODT, FrontPanel
from pdp11.control.rom_loader import attach_boot_rom
from pdp11.control.snapshot import load_snapshot, restore_state, save_snapshot
from pdp11.devices.dl11 import DL11, LINE2_BASE, LINE2_VECTOR
from pdp11.devices.dz11 import DZ11
from pdp11.devices.dz11 import VECTOR_RX as DZ11_VECTOR
from pdp11.devices.kw11l import KW11L
from pdp11.devices.kw11p import KW11P
from pdp11.devices.pc11 import PC11
from pdp11.devices.rh70_rp import RH70, RPDrive
from pdp11.devices.rh70_tu import TU45
from pdp11.devices.rk11_rk05 import RK05, RK11
from pdp11.devices.rl11 import RL11, RLDrive
from pdp11.devices.rx11 import RX11
from pdp11.devices.tm11 import TM11
from pdp11.devices.tqk11 import TQK11
from pdp11.disk_images.container import (
    RK05_SECTOR,
    RK05_SECTORS,
    RK05_SECTORS_OLD,
    RP_GEOMETRY,
    RX01_SECTOR,
    PtImage,
    TapImage,
    open_disk_image,
    open_rk05,
    open_rl,
    open_rp,
)
from pdp11.errors import EmulationError
from pdp11.graphics.framebuffer import VT11, VT11_BASE
from pdp11.graphics.la36 import LA36Frontend
from pdp11.graphics.render_backend import (
    DeviceBackend,
    RawBackend,
    RenderBackend,
    StdioBackend,
)
from pdp11.graphics.terminal import ConsoleTerminal, RawTerminal, TerminalFrontend
from pdp11.session import BAUD_RATES, ENGINES, WINDOWS, Session, choose_engine, run_session
from pdp11.system_clock import SystemClock

_log = logging.getLogger(__name__)

BUS_CYCLE_NS = 150  # nominal Unibus cycle (§5.6) — used ONLY for --throttle pacing

# Device registry: names from profile.default_devices -> (base address, factory).
# Devices whose milestone hasn't landed are skipped with an INFO note (§19.10).
CONSOLE_DL11_BASE = 0o177560
KW11L_BASE = 0o177546
KW11P_BASE = 0o172540
RK11_BASE = 0o177400
RL11_BASE = 0o174400
RX11_BASE = 0o177170
DZ11_BASE = 0o160100
TM11_BASE = 0o172520
TQK11_BASE = 0o174500
PC11_BASE = 0o177550
# RH70_BASE imported from bus.massbus (0o176700)


def octal(text: str) -> int:
    return int(text, 8)


def build_arg_parser() -> argparse.ArgumentParser:
    """CLI surface per §4.1 — --machine has NO default (behavior differs
    fundamentally across machines; guessing a default silently would
    betray the profile-driven design)."""
    p = argparse.ArgumentParser(prog="eleven13", description="DEC PDP-11 emulator")
    p.add_argument("--machine", choices=sorted(PROFILES.keys()),
                   help="which machine to emulate (no default: spec §4.1); needed with every "
                        "option but --gui")
    p.add_argument("--memory", type=octal, metavar="OCT_WORDS",
                   help="RAM size in octal words, overriding the profile max")
    p.add_argument("--disk", action="append", metavar="IMAGE",
                   help="attach a disk image (format detected per §16: RK05/RX01/"
                        "RP06/RP07/RL01/RL02)")
    p.add_argument("--rk", action="append", metavar="IMAGE",
                   help="attach an RK05 image of any length up to a full pack to the "
                        "RK11 (short images are zero-padded); repeat for drives 1-7")
    p.add_argument("--rl", action="append", metavar="IMAGE",
                   help="attach an RL01/RL02 image (raw 256-byte sectors, "
                        "autosized per §16) to the RL11; repeat for drives 1-3")
    p.add_argument("--rp", action="append", metavar="IMAGE",
                   help="attach an RP04/RP06/RP07/RM03/RM05 image to the RH70 (11/70); a "
                        "missing file becomes a blank RP06; repeat for drives 1-7")
    p.add_argument("--tape", action="append", metavar="TAP",
                   help="attach a SIMH .tap magtape (§16) to TM11/TQK11")
    p.add_argument("--tu", action="append", metavar="TAP",
                   help="attach a .tap or .tpc magtape to the TU45 drives on the 11/70's "
                        "Massbus instead of a TM11; repeat for drives 1-7")
    p.add_argument("--papertape", action="append", metavar="PT",
                   help="attach a PC11 paper tape (.pt raw byte stream, §16)")
    p.add_argument("--console", choices=["vt100", "vt52", "la36", "odt", "4010", "raw"],
                   default="vt100",
                   help="console terminal (§8): a DEC VT100 (default), a DEC VT52 or a Tektronix "
                        "4010 graphics terminal in a window; la36 and odt are text where the "
                        "emulator was started; raw is for a terminal program that does its own "
                        "work")
    p.add_argument("--line2", metavar="4010|DEVICE",
                   help="a second serial line, a DL11 at 176500 with vector 300: 4010 connects a "
                        "Tektronix 4010 in a window of its own, anything else is a terminal device")
    p.add_argument("--baud", type=int, choices=BAUD_RATES,
                   help="speed of the line to the 4010, or to the VT100 or VT52 if there is no "
                        "4010 (default: 9600 for a 4010, else 19200)")
    p.add_argument("--engine", choices=ENGINES, default="auto",
                   help="which emulator runs behind the windows: this one, or the faster one in "
                        "pascal/ (default: the faster one if it has been built)")
    p.add_argument("--gui", action="store_true",
                   help="open the start screen, where all of this can be chosen. This is also "
                        "what happens without any option. Needs tkinter")
    p.add_argument("--vt11", action="store_true",
                   help="attach a VT11-class vector display at 176600 with a pixel "
                        "framebuffer for the optional pixel backend (§8)")
    p.add_argument("--boot", choices=BOOT_DEVICES,
                   help="boot from the attached RX01, RK05, RL01/02 or RP06/07 disk, or from "
                        "a TM11 (mt) or TU45 (mm) tape")
    p.add_argument("--bootrom", metavar="FILE",
                   help="M9312 boot PROM image — §13")
    p.add_argument("--switches", type=octal, default=0, metavar="OCT",
                   help="console switch register at 177570, in octal (not on the 11/03 and "
                        "11/94); early Unix boots single-user with 173030")
    p.add_argument("--config", metavar="FILE.json",
                   help="per-run JSON overrides layered over the profile — §4.1")
    p.add_argument("--throttle", action="store_true",
                   help="slow execution to real-machine speed (default: full)")
    p.add_argument("--maxspeed", action="store_true",
                   help="explicit full speed — the default behavior (§14)")
    p.add_argument("--debug", action="store_true",
                   help="extended debugger on HALT (§9)")
    p.add_argument("--save", metavar="FILE",
                   help="write a §15 session snapshot to FILE on exit")
    p.add_argument("--restore", metavar="FILE",
                   help="restore a §15 session snapshot from FILE at startup")
    p.add_argument("--powerfail", nargs="?", const="0o100000", default=None,
                   metavar="OCT_CYCLES",
                   help="inject the power-fail trap (vector 000024, §5.5) at OCT_CYCLES "
                        "(default 0o100000)")
    p.add_argument("--powerrestore", nargs="?", const="0o200000", default=None,
                   metavar="OCT_CYCLES",
                   help="inject the power-restore restart (vector 000024, §5.5) at "
                        "OCT_CYCLES (default 0o200000)")
    return p


def _load_config_overrides(path: str | None) -> dict[str, Any]:
    """--config <json>: per-run overrides (memory_words, devices, volumes)."""
    if not path:
        return {}
    with open(path, encoding="utf-8") as fh:      # user-facing error if unreadable
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"config {path} must be a JSON object")
    return data


def make_terminal(choice: str, backend: RenderBackend) -> TerminalFrontend:
    """--console selection (§8): the DL11 talks to a virtual terminal through
    the TerminalFrontend interface — a raw line to a terminal in a window, the LA36
    hardcopy, or plain text. Only render_backend.py and main.py touch host I/O
    (§8/§19.6)."""
    if choice == "la36":
        return LA36Frontend(backend)
    if choice == "raw":
        return RawTerminal(backend)
    return ConsoleTerminal(backend)


def assemble(args: argparse.Namespace, terminal: TerminalFrontend) -> SystemBoard:
    """Build the machine from the profile + CLI/config overrides (§4.2)."""
    profile: MachineProfile = PROFILES[args.machine]
    overrides = _load_config_overrides(args.config)
    clock = SystemClock()                          # §5.6: deterministic scheduler
    ram_words: int | None = args.memory            # --memory OCT_WORDS (octal, §10.1)
    if ram_words is None and "memory_words" in overrides:
        ram_words = int(str(overrides["memory_words"]), 8)   # config.json override
    board = SystemBoard(profile, clock, ram_words=ram_words)

    if args.switches:
        if board.switch_register is None:
            raise ValueError(f"the {profile.key} has no console switches (--switches)")
        board.switch_register.switches = args.switches & 0o177777

    # boot ROM (M9312 image or the documented non-authentic fallback, §13)
    attach_boot_rom(board, args.bootrom)

    # Devices go in profile order (slot order = daisy-chain priority, §6.1).
    requested = overrides.get("devices", profile.default_devices)
    disks = [open_disk_image(p) for p in (args.disk or [])]   # containers (§16)
    rk_images = [d for d in disks if d.sector_size == RK05_SECTOR
                 and d.sector_count in (RK05_SECTORS, RK05_SECTORS_OLD)]
    rk_images += [open_rk05(p) for p in (args.rk or [])]
    rx_images = [d for d in disks if d.sector_size == RX01_SECTOR]
    rp_images = [d for d in disks if d.sector_count in
                 [g.sector_count for g in RP_GEOMETRY.values()]]
    rp_images += [open_rp(p) for p in (args.rp or [])]
    rl_images = [open_rl(p) for p in (args.rl or [])]        # RL packs (§16)
    tapes = [TapImage(p) for p in (args.tape or [])]          # .tap (§16)
    tu_tapes = [TapImage(p) for p in (args.tu or [])]
    if tapes and tu_tapes:
        raise ValueError("--tape and --tu exclude each other: the TM11 and the TU45 have the "
                         "same interrupt vector")
    paper_tapes = [PtImage(p) for p in (args.papertape or [])]  # .pt (§16)
    if len(rx_images) > 2:
        raise ValueError(f"at most 2 RX01 disks can be attached, not {len(rx_images)}")

    # A device is built when it is on the machine's list or has an image to use.
    # It takes all of its images: the first becomes drive 0, and so on.
    unibus = profile.bus is BusType.UNIBUS
    # Vectors from 300 up go to DL11s first, and then to DZ11s.
    dz11_vector = LINE2_VECTOR + 0o10 if args.line2 else DZ11_VECTOR
    builders: dict[str, Callable[[], tuple[int, BusDevice]]] = {
        "dl11_console": lambda: (CONSOLE_DL11_BASE, DL11(clock, terminal)),
        "kw11l": lambda: (KW11L_BASE, KW11L(clock)),
        "kw11p": lambda: (KW11P_BASE, KW11P(clock)),
        # BIRQ4 on Q-Bus, BR5 on Unibus (E11 default; flagged §22.4)
        "dz11": lambda: (DZ11_BASE, DZ11(clock, br_level=5 if unibus else 4,
                                         vector=dz11_vector)),
        "rk11_rk05": lambda: (RK11_BASE, RK11(clock, board.dma_host, *map(RK05, rk_images))),
        "rx11": lambda: (RX11_BASE, RX11(clock, *rx_images)),
        "rl11": lambda: (RL11_BASE, RL11(clock, board.dma_host, *map(RLDrive, rl_images))),
        "rh70_rp": lambda: (RH70_BASE, RH70(clock, board.massbus_host, *map(RPDrive, rp_images))),
        "rh70_tu": lambda: (TU_BASE, TU45(clock, board.massbus_host, *tu_tapes)),
        "tm11": lambda: (TM11_BASE, TM11(clock, board.dma_host, tapes[0] if tapes else None)),
        "tqk11": lambda: (TQK11_BASE, TQK11(clock, board.dma_host, tapes[0] if tapes else None)),
        "pc11": lambda: (PC11_BASE, PC11(clock, paper_tapes[0] if paper_tapes else None)),
    }
    names = [str(name) for name in requested]
    for name, images in (("rk11_rk05", rk_images), ("rx11", rx_images), ("rh70_rp", rp_images),
                         ("rh70_tu", tu_tapes), ("rl11", rl_images), ("pc11", paper_tapes)):
        if images and name not in names:
            names.append(name)
    if tu_tapes and "tm11" in names:
        names.remove("tm11")
    if tapes and not {"tm11", "tqk11"} & set(names):
        names.append("tm11" if unibus else "tqk11")
    for name in names:
        if name in builders:
            board.attach_device(*builders[name]())
        else:
            _log.info("device %r not implemented until its milestone — skipping", name)
    for path in (*(t.path for t in tapes[1:]), *(p.path for p in paper_tapes[1:])):
        _log.warning("%s ignored: there is only one drive for it", path)
    if args.line2:
        line2 = RawTerminal(DeviceBackend(args.line2))
        board.attach_device(LINE2_BASE, DL11(clock, line2, LINE2_BASE, LINE2_VECTOR))
    if args.vt11:
        board.attach_device(VT11_BASE, VT11(clock, board.dma_host))
    # M8: --restore loads a §15 snapshot AFTER assembly (devices attached), so
    # the saved device/queue state maps onto the freshly attached windows.
    if args.boot and not args.restore:
        boot_from(board, args.boot)
    if args.restore:
        restore_state(board, load_snapshot(args.restore))
        _log.info("restored snapshot %s (profile %s, cycle %d)",
                  args.restore, board.profile.key, board.clock.cycle)
    return board


def run(board: SystemBoard, terminal: TerminalFrontend, throttle: bool = False,
        debug: bool = False, powerfail: int | None = None,
        powerrestore: int | None = None, save: str | None = None) -> int:
    """Run loop: execute until HALT, then hand to ODT (§9) — or to the extended
    debugger with --debug, which also supervises RUN (breakpoints/watchpoints,
    §9). Returns exit code. Wall-clock throttling exists ONLY here, outside
    the deterministic core (§19.6). --powerfail/--powerrestore schedule the
    vector-000024 injection events (§5.5) on the deterministic clock; --save
    writes the §15 snapshot when the session ends."""
    cpu = board.cpu
    panel = FrontPanel(board)
    dbg = Debugger(board, terminal) if debug else None
    if powerfail is not None:
        board.clock.schedule(powerfail, cpu.power_fail_trap)      # vector 000024 (§5.5)
    if powerrestore is not None:
        board.clock.schedule(powerrestore, cpu.power_fail_trap)
    t0 = time.monotonic()
    while True:
        while not cpu.state.halted:
            if dbg is not None:
                if not dbg.supervised_step():      # breakpoint/watchpoint fired
                    panel.halt()
                    break
            else:
                cpu.step()
            if terminal.break_pending():          # BREAK key -> HALT (§13)
                panel.halt()
            if throttle:                           # §14/§19.6: pace to 150 ns/cycle
                target = t0 + board.clock.cycle * BUS_CYCLE_NS / 1e9
                delay = target - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
        shell: ODT = dbg if dbg is not None else ODT(board, terminal)
        action = shell.run()                           # HALT -> ODT/debugger (§9)
        if action == "quit":
            if dbg is not None:
                # §14 instrumentation: ips computed HERE at the §19.6 boundary
                dbg.report_perf(time.monotonic() - t0)
            if save is not None:
                save_snapshot(board, save)            # §15 snapshot on exit
                _log.info("snapshot saved to %s (cycle %d)", save, board.clock.cycle)
            return 0
        panel.run()                                    # G -> RUN (§13)


def _oct_cycles(value: str | None) -> int | None:
    return int(value, 8) if value is not None else None   # octal CLI (§10.1)


def parse_arguments(arguments: list[str]) -> argparse.Namespace:
    parser = build_arg_parser()
    args = parser.parse_args(arguments)
    args.gui = args.gui or not arguments
    if args.machine is None and not args.gui:
        parser.error("--machine is required (no default, spec §4.1). Without any option, "
                     "eleven13 opens a window where you can choose one")
    if args.line2 == "4010" and args.console not in ("vt100", "vt52"):
        parser.error("--line2 4010 is for a second terminal, beside a vt100 or vt52 console")
    return args


def session_from_arguments(arguments: list[str]) -> Session:
    """For the start window: raises ValueError where the command line would exit."""
    errors = io.StringIO()
    try:
        with contextlib.redirect_stderr(errors):
            return session_from(parse_arguments(arguments), arguments)
    except SystemExit as error:
        message = str(error) if isinstance(error.code, str) else errors.getvalue()
        raise ValueError(message.rpartition("error: ")[2].strip()) from error


def session_from(args: argparse.Namespace, arguments: list[str]) -> Session:
    """What the windows need to know: which program to start, and which terminals."""
    from pdp11.gui import instructions_for  # late: gui.py uses this module

    engine = choose_engine(args.engine, second_line=args.line2 is not None)
    return Session([*engine, *engine_arguments(arguments)], console=args.console,
                   second=args.line2 == "4010", baud=args.baud, machine=args.machine,
                   help=instructions_for(PROFILES[args.machine], args))


def engine_arguments(arguments: list[str]) -> list[str]:
    """The command line without what is only for the windows."""
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--gui", action="store_true")
    for name in ("--console", "--baud", "--engine", "--line2"):
        parser.add_argument(name)
    known, rest = parser.parse_known_args(arguments)
    if known.line2 not in (None, "4010"):
        rest += ["--line2", known.line2]
    return rest


def main(argv: list[str] | None = None, backend: RenderBackend | None = None) -> int:
    """Assemble the chosen machine and run until HALT/error."""
    arguments = sys.argv[1:] if argv is None else argv
    args = parse_arguments(arguments)
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    if args.gui:
        from pdp11.gui import run_gui  # lazy: optional host surface (§8)
        return run_gui(args)
    if args.console in WINDOWS and backend is None:
        return run_session(session_from(args, arguments))
    host = backend or (RawBackend() if args.console == "raw" else StdioBackend())
    terminal = make_terminal(args.console, host)      # --console frontend (§8, M7)
    board = assemble(args, terminal)

    try:
        return run(board, terminal, throttle=args.throttle, debug=args.debug,
                   powerfail=_oct_cycles(args.powerfail),
                   powerrestore=_oct_cycles(args.powerrestore),
                   save=args.save)
    except EmulationError as exc:
        # §18.3: crash loudly with the debugger's pasteable state dump
        dump = crash_dump(board, exc)
        for ch in dump:
            terminal.write(ord(ch))
        _log.error("EmulationError crash dump:\n%s", dump)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
