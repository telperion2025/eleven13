# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
The start window (spec §8, §19.6): which PDP-11, with what in its drives, and which
terminals. `eleven13` without options opens it, and so does --gui.

At the top are ready-made systems. Below, a system can be put together by hand, or a
ready-made one can be changed. Start opens the terminals' windows (session.py), and the
start window comes back when the PDP-11 is switched off. It remembers the last system.

What a person chooses is a Setup. It becomes a command line, which main.py reads as if it
had been typed, so there is one place where options are checked.

tkinter is imported late, so that importing this module, and most of the tests, need
neither it nor a screen.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
from argparse import Namespace
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pdp11.config.profiles import PROFILES, CpuCap, MachineProfile
from pdp11.disk_images.container import (
    RK05_SECTOR,
    RK05_SECTORS,
    RL02_SECTORS,
    RL_SECTOR,
    RX01_SECTOR,
    RX01_SECTORS,
)

if TYPE_CHECKING:  # pragma: no cover — typing only
    import tkinter as tk

    from pdp11.session import Terminals

REPOSITORY = Path(__file__).resolve().parent.parent
MY_DISKS = REPOSITORY / "my-disks"              # the copies that ready-made systems write to
SETUP_FILE = os.path.expanduser("~/.eleven13_setup.json")


def gui_available() -> bool:
    """True when stdlib tkinter can be imported (needs libtk + a display at
    run time; import alone works headless)."""
    try:
        import tkinter  # noqa: F401
    except ImportError:
        return False
    return True


ODT_HELP = """\
ODT console (the `@` prompt) — all numbers OCTAL:
  <addr>/      examine word at <addr> (e.g. 1000/)
  <addr>\\      deposit: type the address, press Enter, then type the value
  G [addr]     run from <addr> (default: current address)
  P            proceed from where the PDP-11 stopped
  Q            quit the emulator
  (Enter)      re-examine the current address
  bad input    -> "?" (ODT never crashes on a typo)
"""

DEBUGGER_HELP = """\
Extended debugger (`dbg>` prompt, --debug) — an ODT superset:
  b [addr]  toggle/list PC breakpoints      w [addr]  word watchpoints
  s [n]     single-step n with disassembly  r         register + PSW dump
  m         MMU page dump (11/70, 11/94)    i         interrupt-pending display
  d         device statistics               c         attached disk containers
  p         performance counters            S <file>  snapshot now (§15)
  ?         help
"""

KEYS_HELP = """\
  BREAK or Ctrl-E    stops the PDP-11 and gives the `@` prompt; P goes on
  Backspace          sends DEL, the RUBOUT key
  F1 to F4           PF1 to PF4
  numeric keypad     the VT100's keypad, for the screen editors KED and K52.
                     Without one: the Keypad button, or Ctrl with a digit,
                     period, comma, minus or Return
  mouse              what you select is copied
"""

BOOT_HELP = {
    "11/03": """\
Power-on: CPU starts at 173000 (boot ROM). With an RX01 image attached
(256256-byte .img), an RK05 or an RL01/02, pick "Boot from" (--boot) in the
start window to start RT-11 directly. BREAK drops into ODT; `G 173000`
starts the boot ROM again.
""",
    "11/20": """\
Power-on: NO boot ROM — CPU starts at 000000 with RAM clear, exactly like
the real KD11-B. Either attach an RK05 image and pick "Boot from: rk"
(--boot rk) in the start window, or toggle in a bootstrap by hand (see ODT
deposit below). `G` alone runs the HALT (000000) already at 000000, which
just returns you to `@`.
""",
    "11/70": """\
Power-on: built-in bootstrap at 173000 (non-authentic — supply a real M9312
PROM in the start window to run genuine 173000-series boot code). The MMU is
OFF until boot code sets MMR0 MME. On halt the console shows `^ address`
first (the 11/70 front-panel display). Attach an RL02, RP06 or tape image and
pick it under "Boot from" (--boot) to start an operating system directly.
""",
    "11/94": """\
Power-on: J-11 console boot PROM at 173000, `^ address` halt display, Q22-CD
22-bit map at 0o170400, on-chip CIS+FPJ. Attach an RX01 image or a SIMH
.tap (TQK11 MSCP at 174500).
""",
}


RECENTS_FILE = os.path.expanduser("~/.eleven13_recent_images.json")
RECENTS_LIMIT = 12


def load_recent(path: str = RECENTS_FILE) -> list[str]:
    """Recently attached media paths, most-recent first. Missing/corrupt file
    -> [] (recents are best-effort and must never break startup)."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [p for p in data if isinstance(p, str)][:RECENTS_LIMIT]


def add_recent(path: str, recents_file: str = RECENTS_FILE,
               limit: int = RECENTS_LIMIT) -> list[str]:
    """Record an attached media path at the top of the recents list (deduped,
    capped at `limit`) and persist it. Returns the new list. Best-effort: a
    read-only home dir must never block the GUI."""
    recent = [p for p in load_recent(recents_file) if p != path]
    recent.insert(0, path)
    del recent[limit:]
    try:
        os.makedirs(os.path.dirname(recents_file) or ".", exist_ok=True)
        with open(recents_file, "w", encoding="utf-8") as fh:
            json.dump(recent, fh, indent=1)
    except OSError:
        pass
    return recent


def instructions_for(profile: MachineProfile, args: Namespace) -> str:
    """What the Help button shows: the machine, its media, how it starts, the keys, and
    the console monitor."""
    def yes(has: bool) -> str:
        return "yes" if has else "no"

    lines = [f"PDP-{profile.key} ({profile.cpu_name})",
             f"bus: {profile.bus.name}, physical: {profile.physical_bits} bits, "
             f"MMU: {yes(profile.has_mmu)}, FPU: {yes(profile.has_fpu)}, "
             f"FIS: {yes(profile.has_fis)}, CIS: {yes(profile.has(CpuCap.CIS))}",
             "", "KEYS", KEYS_HELP.rstrip(), ""]
    media = [f"  --{flag} {path}" for flag in MEDIA for path in getattr(args, flag) or []]
    if args.boot:
        media.append(f"  --boot {args.boot} (it starts from that disk or tape)")
    if args.bootrom:
        media.append(f"  --bootrom {args.bootrom}")
    lines += ["ATTACHED MEDIA", *(media or ["  (none)"]), "",
              "BOOT / POWER-ON", BOOT_HELP[profile.key].rstrip(), "",
              "THE CONSOLE MONITOR", ODT_HELP.rstrip()]
    if args.debug:
        lines += ["", DEBUGGER_HELP.rstrip()]
    flags = [f"--{name}" for name in ("throttle", "vt11") if getattr(args, name)]
    flags += [f"--{name} {getattr(args, name)}"
              for name in ("line2", "save", "restore", "powerfail", "powerrestore")
              if getattr(args, name) is not None]
    if args.memory is not None:
        flags.append(f"--memory {args.memory:o} words")
    if flags:
        lines += ["", "OTHER OPTIONS", "  " + ", ".join(flags)]
    lines += ["", "MORE HELP", "  docs/user-manual.md, docs/operator-manual.md"]
    return "\n".join(lines) + "\n"


# -- what can be chosen --------------------------------------------------------------

# Options for media, with what the window calls them
MEDIA = {"disk": "Disk, by its size", "rk": "RK05 disk", "rl": "RL01 or RL02 disk",
         "rp": "RP or RM disk", "tape": "Magnetic tape", "tu": "Magnetic tape on a TU45",
         "papertape": "Paper tape"}
BOOT_NAMES = {"": "nothing: as when switched on", "rx": "RX01 floppy", "rk": "RK05",
              "rl": "RL01 or RL02", "rp": "RP or RM disk", "mt": "tape (TM11)",
              "mm": "tape (TU45)"}
TERMINALS = {"vt100": "DEC VT100 (1978)", "vt52": "DEC VT52 (1975)",
             "4010": "Tektronix 4010 graphics terminal (1972)"}


@dataclass
class Setup:
    """One PDP-11, as chosen in the start window. The numbers are octal, as text."""

    machine: str = "11/03"
    memory: str = ""
    media: list[tuple[str, str]] = field(default_factory=list)      # option, path
    boot: str = ""
    console: str = "vt100"
    second_4010: bool = False
    baud: str = ""
    engine: str = "auto"
    bootrom: str = ""
    switches: str = ""
    save: str = ""
    restore: str = ""
    powerfail: str = ""
    powerrestore: str = ""
    throttle: bool = False
    debug: bool = False
    vt11: bool = False
    more: str = ""                  # other options, as on a command line

    def argv(self) -> list[str]:
        """The same as a command line"""
        argv = ["--machine", self.machine]
        for option, path in self.media:
            argv += ["--" + option, path]
        for name in ("memory", "boot", "console", "baud", "engine", "bootrom", "switches", "save",
                     "restore", "powerfail", "powerrestore"):
            value = getattr(self, name).strip()
            if value:
                argv += ["--" + name, value]
        if self.second_4010 and self.console != "4010":
            argv += ["--line2", "4010"]
        argv += ["--" + name for name in ("throttle", "debug", "vt11") if getattr(self, name)]
        return argv + shlex.split(self.more)


def setup_from(args: Namespace) -> Setup:
    """The options that came with --gui, to begin with"""
    def octal(value: int | None) -> str:
        return "" if value is None else f"{value:o}"

    return Setup(
        machine=args.machine, memory=octal(args.memory),
        media=[(option, path) for option in MEDIA for path in getattr(args, option) or []],
        boot=args.boot or "", console=args.console if args.console in TERMINALS else "vt100",
        second_4010=args.line2 == "4010", baud=str(args.baud or ""), engine=args.engine,
        bootrom=args.bootrom or "", switches=octal(args.switches or None), save=args.save or "",
        restore=args.restore or "", powerfail=args.powerfail or "",
        powerrestore=args.powerrestore or "", throttle=args.throttle, debug=args.debug,
        vt11=args.vt11, more=shlex.join(["--config", args.config]) if args.config else "")


def load_setup(path: str = SETUP_FILE) -> Setup | None:
    """The system that was started last, or None"""
    try:
        with open(path, encoding="utf-8") as file:
            data = json.load(file)
        setup = Setup(**data)
        setup.media = [(str(option), str(name)) for option, name in setup.media if option in MEDIA]
        known = Setup()
        if (setup.machine in PROFILES and setup.console in TERMINALS and setup.boot in BOOT_NAMES
                and all(isinstance(value, type(getattr(known, name)))
                        for name, value in asdict(setup).items())):
            return setup
    except (OSError, ValueError, TypeError):
        pass
    return None


def save_setup(setup: Setup, path: str = SETUP_FILE) -> None:
    try:
        with open(path, "w", encoding="utf-8") as file:
            json.dump(asdict(setup), file, indent=1)
    except OSError:
        pass                        # then it is not remembered


def guess_media(path: str) -> str:
    """The option for a file that is to be attached, from its name and size"""
    name = path.lower()
    if name.endswith((".tap", ".tpc")):
        return "tape"
    if name.endswith((".pt", ".ptap", ".bic")):
        return "papertape"
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    if size == RX01_SECTOR * RX01_SECTORS:
        return "disk"
    if ".rl" in name or "rtv5rl" in name:
        return "rl"
    if size <= RK05_SECTORS * RK05_SECTOR:
        return "rk"
    if size <= RL02_SECTORS * RL_SECTOR:
        return "rl"
    return "rp"


# -- ready-made systems --------------------------------------------------------------

@dataclass(frozen=True)
class ReadyMade:
    name: str
    description: str
    setup: Setup                    # its media are names in MY_DISKS
    originals: dict[str, str]       # name in MY_DISKS: what it is a copy of, or "" if blank


READY_MADE = (
    ReadyMade("PDP-11/03 with a VT52 and a Tektronix 4010",
              "RT-11 V4. Type RUN DX0:TEKDEM at the dot to draw on the 4010.",
              Setup("11/03", media=[("rk", "rt11-v4.rk05"), ("disk", "tekdem.rx01")], boot="rk",
                    console="vt52", second_4010=True),
              {"rt11-v4.rk05": "images/RTV4RK.00", "tekdem.rx01": "demos/tek4010/tekdem.rx01"}),
    ReadyMade("PDP-11/20 with a VT100",
              "RT-11 V4. Type HELP at the dot, or RUN KED for the screen editor.",
              Setup("11/20", media=[("rk", "rt11-v4.rk05")], boot="rk"),
              {"rt11-v4.rk05": "images/RTV4RK.00"}),
    ReadyMade("PDP-11/70 with a VT100",
              "RT-11 V5.3 as it was delivered, with a second, blank disk to install it on.",
              Setup("11/70", memory="400000",
                    media=[("rl", "rt11-v5.3.rl02"), ("rl", "blank.rl02")], boot="rl"),
              {"rt11-v5.3.rl02": "images/RTV5RL.03", "blank.rl02": ""}),
)


def prepare(system: ReadyMade, disks: Path = MY_DISKS) -> Setup:
    """Its setup, with copies of its disks where they are not there yet. The PDP-11 writes to
    the copies, and they are kept."""
    disks.mkdir(exist_ok=True)
    for name, original in system.originals.items():
        if original and not (disks / name).exists():
            shutil.copyfile(REPOSITORY / original, disks / name)
    return replace(system.setup, media=[(option, str(disks / name))
                                        for option, name in system.setup.media])


# -- the window ----------------------------------------------------------------------

class StartWindow:
    def __init__(self, root: tk.Tk, setup: Setup) -> None:
        import tkinter as tk
        from tkinter import ttk

        self._root = root
        self._media: list[tuple[str, str]] = []
        self.terminals: Terminals | None = None
        self._text: dict[str, tk.StringVar] = {}
        self._flags: dict[str, tk.BooleanVar] = {}
        root.title("eleven13")
        root.protocol("WM_DELETE_WINDOW", root.quit)
        page = ttk.Frame(root, padding=14)
        page.pack(fill=tk.BOTH, expand=True)
        page.columnconfigure(0, weight=1)

        self._ready = ready = ttk.LabelFrame(page, text="Ready-made systems", padding=10)
        ready.grid(row=0, sticky="ew")
        ready.columnconfigure(0, weight=1)
        for row, system in enumerate(READY_MADE):
            ttk.Label(ready, text=system.name).grid(row=2 * row, column=0, sticky="w")
            ttk.Label(ready, text=system.description, foreground="#777777").grid(
                row=2 * row + 1, column=0, sticky="w", pady=(0, 8))
            ttk.Button(ready, text="Start", command=self._starter(system)).grid(
                row=2 * row, column=1, rowspan=2, padx=(12, 0))

        own = ttk.LabelFrame(page, text="Your own", padding=10)
        own.grid(row=1, sticky="ew", pady=(12, 0))
        own.columnconfigure(1, weight=1)
        self._choice(own, 0, "Machine", "machine", {name: f"PDP-{name}" for name in PROFILES})
        ttk.Label(own, text="Disks and tapes").grid(row=1, column=0, sticky="nw", pady=3)
        self._drives = ttk.Treeview(own, columns=("kind", "file"), show="headings", height=4,
                                    selectmode="browse")
        self._drives.heading("kind", text="Kind", anchor="w")
        self._drives.heading("file", text="File", anchor="w")
        self._drives.column("kind", width=170, stretch=False)
        self._drives.column("file", width=420)
        self._drives.grid(row=1, column=1, sticky="ew", pady=3)
        buttons = ttk.Frame(own)
        buttons.grid(row=2, column=1, sticky="w")
        ttk.Button(buttons, text="Add…", command=self._add).pack(side=tk.LEFT)
        ttk.Button(buttons, text="New blank disk…", command=self._add_blank).pack(side=tk.LEFT)
        self._recent = tk.Menu(root, tearoff=False)
        recent = ttk.Menubutton(buttons, text="Recent", menu=self._recent)
        recent.pack(side=tk.LEFT)
        self._kind = tk.Menu(root, tearoff=False)
        for option, name in MEDIA.items():
            self._kind.add_command(label=name, command=self._kind_setter(option))
        ttk.Menubutton(buttons, text="Change kind", menu=self._kind).pack(side=tk.LEFT)
        ttk.Button(buttons, text="Remove", command=self._remove).pack(side=tk.LEFT)
        self._choice(own, 3, "Start from", "boot", BOOT_NAMES)
        self._choice(own, 4, "Terminal", "console", TERMINALS)
        self._flag(own, "second_4010", "and a Tektronix 4010 on a second line").grid(
            row=5, column=1, sticky="w")
        self._more_shown = tk.BooleanVar()
        ttk.Checkbutton(own, text="More options", variable=self._more_shown,
                        command=self._show_more).grid(row=6, column=0, sticky="w", pady=(8, 0))
        self._more = ttk.Frame(own)
        self._fill_more(self._more)

        bottom = ttk.Frame(page)
        bottom.grid(row=2, sticky="ew", pady=(12, 0))
        ttk.Button(bottom, text="Start", command=self._start_own, default="active").pack(
            side=tk.RIGHT)
        ttk.Button(bottom, text="Quit", command=root.quit).pack(side=tk.RIGHT)
        root.bind("<Return>", lambda _event: self._start_own())
        self.show(setup)

    # -- making the form -----------------------------------------------------------------
    def _choice(self, frame: Any, row: int, label: str, name: str, choices: dict[str, str]) -> None:
        """A list to choose from. The variable holds the option's value, not its description."""
        import tkinter as tk
        from tkinter import ttk

        variable = self._text[name] = tk.StringVar()
        ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=3)
        box = ttk.Combobox(frame, values=list(choices.values()), state="readonly", width=44)
        box.grid(row=row, column=1, sticky="w", pady=3)
        values = list(choices)
        box.bind("<<ComboboxSelected>>", lambda _event: variable.set(values[box.current()]))
        variable.trace_add("write", lambda *_: box.current(values.index(variable.get())))

    def _flag(self, frame: Any, name: str, label: str) -> Any:
        import tkinter as tk
        from tkinter import ttk

        self._flags[name] = tk.BooleanVar()
        return ttk.Checkbutton(frame, text=label, variable=self._flags[name])

    def _fill_more(self, frame: Any) -> None:
        import tkinter as tk
        from tkinter import filedialog, ttk

        from pdp11.session import BAUD_RATES

        self._choice(frame, 0, "Speed of the line to the 4010,\nor else to the terminal", "baud",
                     {"": "usual", **{str(rate): f"{rate} baud" for rate in BAUD_RATES}})
        self._choice(frame, 1, "Emulator", "engine",
                     {"auto": "the fast one, if it has been built", "python": "Python",
                      "pascal": "Free Pascal (fast)"})
        entries = (("memory", "Memory in words, octal", None),
                   ("switches", "Console switches, octal", None),
                   ("bootrom", "Boot PROM image", filedialog.askopenfilename),
                   ("restore", "Go on from the snapshot", filedialog.askopenfilename),
                   ("save", "Write a snapshot at the end", filedialog.asksaveasfilename),
                   ("powerfail", "Power failure after cycles, octal", None),
                   ("powerrestore", "Power back after cycles, octal", None),
                   ("more", "Options, as for the command line", None))
        for row, (name, label, dialog) in enumerate(entries, 2):
            variable = self._text[name] = tk.StringVar()
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=2)
            ttk.Entry(frame, textvariable=variable, width=46).grid(row=row, column=1, sticky="w")
            if dialog is not None:
                ttk.Button(frame, text="Choose…", command=self._chooser(variable, dialog)).grid(
                    row=row, column=2)
        for row, (name, label) in enumerate((
                ("throttle", "As slow as the real machine"),
                ("debug", "Debugger when the PDP-11 stops"),
                ("vt11", "VT11 display processor")), 2 + len(entries)):
            self._flag(frame, name, label).grid(row=row, column=1, sticky="w")

    def _show_more(self) -> None:
        if self._more_shown.get():
            self._ready.grid_remove()           # there is not room for everything
            self._more.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        else:
            self._more.grid_remove()
            self._ready.grid()

    @staticmethod
    def _chooser(variable: tk.StringVar, dialog: Callable[[], str]) -> Callable[[], None]:
        def choose() -> None:
            path = dialog()
            if path:
                variable.set(path)
        return choose

    # -- the drives ------------------------------------------------------------------------
    def _show_media(self) -> None:
        self._drives.delete(*self._drives.get_children())
        for number, (option, path) in enumerate(self._media):
            self._drives.insert("", "end", iid=str(number), values=(MEDIA[option], path))
        self._recent.delete(0, "end")
        for path in load_recent():
            self._recent.add_command(label=path, command=self._adder(path))

    def _attach(self, path: str, option: str = "") -> None:
        self._media.append((option or guess_media(path), path))
        self._show_media()

    def _adder(self, path: str) -> Callable[[], None]:
        return lambda: self._attach(path)

    def _add(self) -> None:
        from tkinter import filedialog
        for path in filedialog.askopenfilenames(title="Disk and tape images"):
            self._attach(path)

    def _add_blank(self) -> None:
        """A file that does not exist becomes a blank disk when the PDP-11 starts."""
        from tkinter import filedialog, messagebox
        path = filedialog.asksaveasfilename(title="A new blank RL02 disk", confirmoverwrite=False,
                                            defaultextension=".rl02")
        if path and os.path.exists(path):
            messagebox.showinfo("eleven13", "That file exists. It was not changed. "
                                "Use Add… to attach it.")
        elif path:
            self._attach(path, "rl")

    def _selected(self) -> int | None:
        selection = self._drives.selection()
        return int(selection[0]) if selection else None

    def _kind_setter(self, option: str) -> Callable[[], None]:
        def change() -> None:
            number = self._selected()
            if number is not None:
                self._media[number] = (option, self._media[number][1])
                self._show_media()
        return change

    def _remove(self) -> None:
        number = self._selected()
        if number is not None:
            del self._media[number]
            self._show_media()

    # -- the setup ---------------------------------------------------------------------------
    def show(self, setup: Setup) -> None:
        for name, variable in self._text.items():
            variable.set(getattr(setup, name))
        for name, flag in self._flags.items():
            flag.set(getattr(setup, name))
        self._media = list(setup.media)
        self._show_media()

    def setup(self) -> Setup:
        chosen: dict[str, Any] = {name: variable.get()
                                  for name, variable in (self._text | self._flags).items()}
        return Setup(media=list(self._media), **chosen)

    # -- starting ------------------------------------------------------------------------------
    def _starter(self, system: ReadyMade) -> Callable[[], None]:
        def start() -> None:
            try:
                setup = prepare(system)
            except OSError as error:
                self._complain(f"The disks cannot be copied: {error}")
                return
            self.show(setup)
            self.start(setup)
        return start

    def _start_own(self) -> None:
        self.start(self.setup())

    def _complain(self, message: str) -> None:
        from tkinter import messagebox
        messagebox.showerror("eleven13", message, parent=self._root)

    def start(self, setup: Setup) -> None:
        from pdp11.main import session_from_arguments
        from pdp11.session import Terminals

        argv = setup.argv()
        try:
            session = session_from_arguments(argv)
            terminals = Terminals(self._root, session, self._ended)
        except (ValueError, OSError) as error:
            self._complain(str(error))
            return
        save_setup(setup)
        for _, path in setup.media:
            add_recent(path)
        self.terminals = terminals
        self._root.withdraw()

    def _ended(self, message: str) -> None:
        self.terminals = None
        self._show_media()                      # the list of recent ones has changed
        self._root.deiconify()
        if message:
            self._complain(message[-2000:])


def run_gui(args: Namespace) -> int:
    """Show the start window until it is closed. Returns the exit code."""
    from pdp11.session import open_root

    root = open_root("The start window")
    setup = setup_from(args) if args.machine else load_setup()
    StartWindow(root, setup or Setup())
    root.mainloop()
    root.destroy()
    return 0


__all__ = ["BOOT_HELP", "DEBUGGER_HELP", "ODT_HELP", "READY_MADE", "RECENTS_FILE", "Setup",
           "StartWindow", "add_recent", "gui_available", "guess_media", "instructions_for",
           "load_recent", "load_setup", "prepare", "run_gui", "save_setup", "setup_from"]
