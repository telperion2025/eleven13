# eleven13 User Manual

How to run the emulator: its windows, the command line, machine selection, console, debugger,
snapshots and fault injection. The binding specification is
[DESIGN.md](../DESIGN.md); this manual documents the user-facing surface.

## 1. Installation

```sh
uv sync --extra dev     # Python >=3.11,<3.13 pinned via .python-version + uv.lock
```

The emulator core has **no runtime dependencies** (stdlib only, spec §18.1).
Optional extras: `dev` (pytest, ruff, mypy — needed for the quality gates) and
`pixel` (pygame, for the optional pixel render backend, spec §8).

## 2. Command line

`eleven13` without options opens the start window (§7), where all of this can be chosen. With
options it starts at once, and opens the windows of the terminals.

```
eleven13 --machine {11/03,11/20,11/70,11/94} [options]
python -m pdp11.main --machine 11/20 ...     # identical, module form
```

| Option | Meaning | Milestone |
|---|---|---|
| `--machine {11/03,11/20,11/70,11/94}` | Selects the emulated model. Deliberately no default (spec §4.1); needed with every option but `--gui`. | M1 |
| `--memory OCT_WORDS` | RAM size in **octal** words, overriding the profile ceiling. The 11/70 and 11/94 have 4 MB by default. RT-11 V5.3 and RSX-11D check all of it when they start, which takes about a minute; `--memory 400000` (256 KB) starts in seconds. | M1 (parsed) |
| `--disk IMAGE` | Attach a disk image; format auto-detected from file size per spec §16 (repeatable). Dispatched by container: RK05-sized → RK11 at 177400, RX01-sized → RX11 at 177170, RP-sized (512-byte sectors) → RH70 at 176700 (Massbus). | M3/M4/M5 |
| `--rk IMAGE` | Attach an RK05 image of any length up to a full pack (repeatable). Short images, such as `images/RTV4RK.00`, are zero-padded in memory. | |
| `--rl IMAGE` | Attach an RL01/RL02 image to the RL11 at 174400 (repeatable). Raw 256-byte sectors; any 256-aligned file up to RL02 capacity autosizes and zero-pads (SIMH AUTOSIZE, §16). RL images take this flag, not `--disk`, so partial RK05 files stay unambiguous. A missing file becomes a blank RL02. | post-M8 |
| `--rp IMAGE` | Attach an RP04, RP06, RP07, RM03 or RM05 image to the RH70 at 176700 (repeatable). The size says which drive it is; a shorter file is padded, and a missing file becomes a blank RP06. | |
| `--tape TAP` | Attach a SIMH `.tap` magtape (§16), or a `.tpc` one (read-only), to the TM11 at 172520 (Unibus) or the TQK11 MSCP controller at 174500 (Q-Bus, 11/94 default). Only the first tape is used: there is one drive. | post-M8 |
| `--tu TAP` | Attach a `.tap` or `.tpc` magtape to a TU45 drive on the 11/70's second Massbus controller, at 172440, instead of a TM11 (repeatable, up to 8 drives). RSX-11D's system generation needs it. | |
| `--papertape PT` | Attach a PC11 paper tape (SIMH `.pt` = raw byte stream, read-only in v1, §16) to the PC11 at 177550. | post-M8 |
| `--console {vt100,vt52,4010,la36,odt,raw}` | The console terminal. `vt100` (default), `vt52` and `4010` (Tektronix graphics terminal) are windows, see §7 and §8. `odt` is text where the emulator was started, for scripts and computers without a screen, and `la36` is a DECwriter: text that comes a line at a time. `raw` passes every character on unchanged, for a terminal program that does its own work. | M7 |
| `--line2 {4010,DEVICE}` | A second serial line: a DL11 at **176500** (RCSR; RBUF 176502, XCSR 176504, XBUF 176506) with the vectors **300** (receive) and **304** (transmit), BR4. `4010` puts a Tektronix 4010 on it, in a window beside a `vt100` or `vt52` console. Anything else is a terminal device, such as `/dev/ttyUSB0`. The DZ11 moves to the vectors 310 and 314. | |
| `--baud N` | Speed of the line to the 4010, or to the VT100 or VT52 if there is no 4010: 150, 300, 600, 1200, 2400, 4800, 9600 (usual for a 4010) or 19200 (usual for the others). | |
| `--engine {auto,python,pascal}` | Which emulator runs behind the windows: this one, or the much faster one in Free Pascal, `pascal/build/eleven13`. `auto` takes the fast one if it has been built and can do what is asked. | |
| `--gui` | Open the start window (§7), filled in from the other options. | post-M8 |
| `--vt11` | Attach a VT11-class vector display at 176600 (DPC/MPR/XPR/YPR + display-list engine) rendering into a pixel framebuffer for the optional pixel backend (§8). | post-M8 |
| `--boot {rx,rk,rl,rp,mt,mm}` | Boot from drive 0 of the RX01, RK05, RL01/02 or RP controller, or from the TM11 (`mt`) or TU45 (`mm`) tape: loads its boot block at 000000 and starts it, as a DEC boot ROM would. | |
| `--switches OCT` | Console switch register at 177570 (11/20 and 11/70). Early Unix starts single-user with 173030. | |
| `--bootrom FILE` | Load an M9312 512-word boot PROM image (spec §13). Without it, a simplified built-in bootstrap is used — documented as **non-authentic**. | M2/M3 |
| `--config FILE.json` | Per-run overrides (memory size, devices, volumes) layered over the profile; see `pdp11/config/config.json` for the schema example. | M2+ |
| `--throttle` | Slow execution to real-machine speed. Default is full speed (`--maxspeed` stance, spec §14). Throttling lives only in `main.py`, never in the machine core. | M2+ |
| `--maxspeed` | Explicit no-throttle (default behavior). | M2+ |
| `--debug` | Extended debugger: supervises RUN (breakpoints/watchpoints) and owns the HALT shell (spec §9). | M7 |
| `--save FILE` / `--restore FILE` | Session snapshot save/restore (spec §15) — saved on exit, restored after assembly. | M8 |
| `--powerfail [OCT_CYCLES]` / `--powerrestore [OCT_CYCLES]` | Inject the power-fail / power-restore trap through vector 000024 at the given bus cycle (default 0o100000 / 0o200000), so OS shutdown/restart code paths are testable (spec §5.5, §11.9). | M8 |

All numeric CLI arguments that denote machine quantities are **octal**
(spec §10.1), e.g. `--memory 0o20000`.

### Current M5/M6 behavior

All four profiles assemble and run. On the **11/70** (`--machine 11/70`)
the machine comes up with the KD11-Z: 22-bit physical memory, the MMU
(off until MMR0 MME is set — boot code maps the kernel APRs first), the
Unibus map, the RH70 Massbus controller at 176700 with the drives given by
`--rp`, and the FP11. On the **11/94**
(`--machine 11/94`) the J-11 (DCJ-11) brings on-chip CIS string instructions
and the FPJ (FP11-compatible), an MMU like the 11/70's, and the
Q22-CD 22-bit Q-Bus map at 0o170400. HALT drops to ODT, which on MMU
machines prints the `^ address` display first (spec §13). Examples:

```sh
eleven13 --machine 11/70 --rp system.dsk --rp data.dsk --boot rp
eleven13 --machine 11/94 --disk rt11.rx01 --boot rx
```

Repeating `--rk`, `--rl`, `--rp` or `--disk` adds drives: the first image is
drive 0, the second drive 1, and so on (8 RK05, 4 RL01/02, 8 RP, 2 RX01).

### M7: terminal frontends and the debugger

`--console` selects the terminal that the DL11 console talks to. The VT100, the VT52 and the
Tektronix 4010 are windows (§7, §8), and all are strictly 7-bit devices: host keys with no 7-bit
equivalent do nothing. `--debug` turns the HALT shell into the extended debugger and supervises
RUN with breakpoints/watchpoints (see §4).

## 3. Running a machine and the console

The flow is:

1. `eleven13 --machine 11/03 --disk rk0.img --boot rk` assembles the machine
   from the profile and boots the disk. Without `--boot` it starts at the
   profile's power-on PC (spec §13).
2. The console's window opens (`--console vt100` is the default).
3. On HALT, or BREAK (Ctrl-E in a window; Ctrl-C with `--console odt`), control falls to
   **ODT** — the `@` prompt: `/` examine, `\` deposit, `G` go, `P` proceed, octal addresses only (spec §9) — or to the
   extended debugger with `--debug`.

## 4. Debugger (`--debug`, M7)

The debugger is an ODT superset under the `dbg>` prompt (all addresses octal):

| Command | Action |
|---|---|
| `<oct>/`, `<oct>\`, `G [oct]`, `Q` | ODT examine / deposit / go / quit (§9) |
| `b [oct]` | toggle a PC breakpoint / list breakpoints |
| `w [oct]` | toggle a word-address watchpoint / list watchpoints |
| `s [n]` | single-step n instructions with disassembly |
| `r` | register + PSW dump |
| `m` | MMU page dump (6 APR sets + MMR0-3) on 11/70, 11/94 |
| `i` | interrupt-pending display (per device + arbiter grant vs PSW IPL) |
| `d` | device statistics (name/base/window/DMA/interrupt/drive counters) |
| `c` | container inspection (attached disk images) |
| `p` | performance counters (§14: instructions, bus cycles, per-opcode-group costs) |
| `?` | help |

Breakpoints and watchpoints also fire during RUN (the debugger supervises
each instruction). Performance counters are pure counts inside the emulator;
instructions/second is computed at the `main.py` boundary, the only place
wall-clock is allowed next to the render backend (§19.6). Emulator bugs
(`EmulationError`, spec §18.3) print a pasteable crash dump — registers, PC,
last 8 dispatched opcodes, clock cycle — and exit 1.

## 5. Snapshots (`--save` / `--restore`, M8)

A snapshot captures the full CPU state (incl. FP11 and per-mode SP banks),
MMU/map state (11/70, 11/94), RAM/ROM contents, every device's registers and
internal state (each device implements `serialize()`/`deserialize()` as part
of the `BusDevice` contract, spec §15), and the scheduler's event queue +
cycle counter + sequence allocator. Restore is exact: continuing from a
snapshot produces byte-identical subsequent bus traffic (spec §11.8), pinned
by `test_snapshot.py` and `test_determinism.py`. Format: a JSON wrapper
(`format`/`version`/`profile`/`created` header) around a zlib+base64 binary
core image — still introspectable in a hex editor. In the debugger, `S <file>`
snapshots at the current breakpoint/halt (§15).

```sh
eleven13 --machine 11/70 --rp system.dsk --boot rp --save boot.snap.json
# ... later:
eleven13 --machine 11/70 --rp system.dsk --boot rp --restore boot.snap.json
```

Restoring a snapshot into a different profile (or RAM size) is rejected with
an actionable `ValueError` (§18.3 layer 3).

## 6. Power-fail / power-restore (`--powerfail` / `--powerrestore`, M8)

`--powerfail OCT_CYCLES` schedules the vector-000024 power-fail trap on the
deterministic clock; `--powerrestore OCT_CYCLES` schedules the restore
restart the same way. The handler at 000024 sees the usual pushed PC/PSW; the
"≥ 2 ms simulated runtime remaining" of the real machine is the cycle gap you
choose between the two flags. RSTS/RSX-style orderly shutdown and auto-restart
code paths become testable without real power events (spec §5.5, §11.9) —
`test_console.py::test_powerfail_and_restore_trap_vector_024` shows the shape.

## 7. The windows

![A VT52 and a Tektronix 4010 on one PDP-11/03](windows.png)

```sh
uv run eleven13
```

opens the **start window**. On a Mac, a double click on `Eleven13.app` in the repository does the
same without a terminal; drag it to the Dock to have it at hand. It needs
[uv](https://docs.astral.sh/uv), and builds the fast Pascal emulator if `fpc` is installed. The
windows need tkinter, which is part of Python on macOS; on Linux install `python3-tk`.

**Ready-made systems** start with one click:

| | |
|---|---|
| PDP-11/03 with a VT52 and a Tektronix 4010 | RT-11 V4. `RUN DX0:TEKDEM` draws on the 4010 |
| PDP-11/20 with a VT100 | RT-11 V4 |
| PDP-11/70 with a VT100 | RT-11 V5.3 as it was delivered, and a blank disk. Press Return and answer its questions to install it on the blank disk |

They work on copies of the disks, in `my-disks/`. What you do there is kept. To begin afresh, delete
the copy.

**Your own** is for everything else: the machine, any number of disks and tapes, what to start from,
the terminal, and a 4010 on a second line. *Add…* guesses the kind of a disk from its size and name;
*Change kind* corrects it. *More options* has the rest of §2. The last system is remembered in
`~/.eleven13_setup.json`.

When the PDP-11 is switched off, by **Power off**, by closing a window, or by `Q` at the `@` prompt,
the start window comes back.

### The VT100 and the VT52

| | |
|---|---|
| **BREAK** or Ctrl-E | stops the PDP-11 and gives the `@` prompt. `P` goes on. Ctrl-C goes to the PDP-11 |
| Backspace | sends DEL, the VT100's DELETE and RT-11's rubout |
| arrow keys, F1 to F4 | the arrow keys and PF1 to PF4 |
| numeric keypad | the VT100's keypad, for the screen editors KED (VT100) and K52 (VT52) |
| Ctrl with a digit, period, comma, minus or Return | the same, for a keyboard without a keypad |
| **Keypad** | shows the keypad, to click on |
| mouse | what you select is copied. Paste types it in |

The window can have any size; the characters grow with it. The VT100 has the scrolling region, 80 and
132 columns, bold, underline, blink and reverse, the line-drawing characters, large characters, and
the VT52 mode. It does not have smooth scroll, the four lamps or a printer. Characters of double
width are drawn with double spacing.

The console and the second line look to a program like this:

| | Receive status, data | Transmit status, data | Vectors |
|---|---|---|---|
| console | 177560, 177562 | 177564, 177566 | 60, 64 |
| second line (4010) | 176500, 176502 | 176504, 176506 | 300, 304 |

Each window has its own line, with a real line's speed. The emulator is a separate process without a
window.

## 8. The Tektronix 4010 graphics terminal

![A surface drawn by an 11/03 on the 4010](tek4010.png)

The 4010 (1972) draws lines on a storage tube: what the beam has written stays until the whole
screen is erased. It hangs on a serial line, so any PDP-11 that can print can draw. It can be the console
(`--console 4010`), or it can be on a second line beside a VT100 or VT52 (`--line2 4010`), so that
you type on one and draw on the other.

The first ready-made system in the start window (§7) is an 11/03 with both. The same from the command
line:

```sh
cp images/RTV4RK.00 work.rk05
cp demos/tek4010/tekdem.rx01 demo.rx01
uv run eleven13 --machine 11/03 --rk work.rk05 --disk demo.rx01 --boot rk --console vt52 --line2 4010
```

At the `.` prompt type `RUN DX0:TEKDEM`. The demonstration draws three pictures, and lets you draw
with the crosshair. It draws on the second line if there is one, and else on the console. Its source, [TEKDEM.MAC](../demos/tek4010/TEKDEM.MAC), is on the floppy too.

2.11BSD has programs that draw on it, when it is the console:

```sh
echo 0 0 1 8 2 -6 3 5 4 -4 5 3 6 -2 7 1 8 0 | spline -n 200 | graph | plot -T4013
```

### Using it

| | |
|---|---|
| **PAGE** | erases the screen, with the flash of the real one |
| **RESET** | puts the cursor at the top left, and erases nothing |
| **MAKE COPY** | saves the picture as `tek4010-copy-1.svg` (then 2, 3 ...) in the current directory |
| crosshair | appears when a program asks for a position. Move it with the mouse or the arrow keys (Shift: ten points at a time). Then press the key that the program expects; a mouse click is a space |

Text does not scroll. After 35 lines it goes on in a second column, in the middle of the screen,
over whatever is there. When that is full too, the terminal waits until you press PAGE or the space
bar. Press PAGE before a long listing. After 90 seconds without anything new the picture is dimmed,
to save the tube; any key brings it back.

When the 4010 is the console, Ctrl-E is the BREAK key, as on the VT100, and stops the PDP-11 at the
`@` prompt. When you close the window, the PDP-11 stops, and the snapshot of `--save` is written.

### Programming it

Control characters: `ESC FF` erases, `GS` starts graph mode, `US` or `CR` ends it, `ESC SUB` shows
the crosshair, `ESC ENQ` asks where the beam is, `ESC ETB` makes a copy. In graph mode a point is
four characters, and each point after the first draws a line to it. x is 0 to 1023, y is 0 to 779,
upwards:

| Character | Value | May be left out |
|---|---|---|
| high y | 40 (octal) + y / 32 | if it is the same as last time |
| low y | 140 + y mod 32 | if it and high x are the same |
| high x | 40 + x / 32 | if it is the same |
| low x | 100 + x mod 32 | never: this one draws |

RT-11 starts a new line after 80 characters, which would end graph mode, so TEKDEM writes to the
serial interface directly.

When the page is full, the 4010 takes nothing more, and the transmitter of its line does not become
ready until the page has been erased. The console goes on working.

### With another emulator

`tek4010 COMMAND...` puts the terminal on the line of any program that uses a terminal, for example
`uv run tek4010 --baud 2400 eleven13 --machine 11/20 --console raw`. The program must pass NUL and
DEL on, because DEL is a coordinate; `--console raw` does.

### What is not like the real one

The keyboard also sends lower case, which the real one could not (the screen shows capitals). The
crosshair has a mouse instead of thumbwheels. A page that is full also accepts the space bar.

The model follows Tektronix's 4010 Users Manual (070-1225-00) and Maintenance Manual (070-1183-01).

## 9. Exit status

`0` on clean HALT-to-ODT exit; non-zero on user-facing misuse (bad arguments,
unreadable image) with an actionable message. Hardware-signaling conditions
inside the machine (`BusInit`) are never user-visible exceptions — the
machine layer routes them to the trap vectors (spec §18.3).
