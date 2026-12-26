# eleven13 Operator's Manual

What each machine does from power-on, how the console/panel behaves, and how
to bootstrap. Source: DESIGN.md §13 (power-on state and boot sequence) and
§9 (ODT). Numbers are octal throughout (spec §10.1).

## 1. Power-on behavior per machine

The CPU core has an explicit **power-on state** (registers cleared, PSW = 0,
memory zeroed except diagnostic RAM-test mode, PC from the profile) —
distinct from the HALT state. Assembled by the profile, never hard-coded.

| Machine | Power-on behavior |
|---|---|
| **11/03** | KD11-F starts at octal **173000** (boot ROM). Console ODT is reachable with the BREAK key / halt switch. |
| **11/20** | **No ROM at all**: starts at octal **000000** in whatever RAM the operator toggles in via the console switches (in the emulator: manual deposit via ODT, or auto-load from a script file). See §3 below for the original bin-load ritual. |
| **11/70** | Microcode-loads from the boot ROMs (M9312 secondary ROM at octal 173000; console ROM at 165xxx per the 11/70 handbook). M5: the emulator boots the built-in (non-authentic) bootstrap at 173000, reproduces the `^ address` display on halt — ODT prints `^` + PC before the `@` prompt on MMU machines — and models the MMU (off at power-on until MMR0 MME is set, as on real hardware). |
| **11/94** | Console microcode boot from the 2 KB boot PROM at octal **173000**, with the extended 4-slot state save (spec §5.4/§5.5). M6: J-11 (DCJ-11) with on-chip CIS+FPJ, MMU with I/D via MMR0 bit 3, Q22-CD 22-bit map at 0o170400; the built-in bootstrap boots and ODT shows `^ address`. (Real 11/94 hardware is Unibus — the spec's Q22-CD assignment is followed and flagged §22.1.) |

`--bootrom <file>` supplies a **512-word M9312 boot PROM image** so any of the
four profiles can run real DEC 173000-series boot code (XXDP boot, TU tape
boot, RP/RM disk boot ROMs). Without it the emulator falls back to a
simplified built-in bootstrap, clearly documented as **non-authentic**
(spec §13). `--boot {rx,rk,rl,rp,mt,mm}` needs no PROM: it loads the boot block of
that disk or tape itself, on all four machines.

## 2. Console switch / front-panel semantics

The emulator models the front panel as a **two-state control** — `RUN` and
`HALT` external events (`pdp11/control/front_panel.py`) — never by stopping
mid-cycle or corrupting machine state (spec §13):

- **11/03, 11/94:** BREAK key transitions RUN → HALT into ODT.
- **11/70:** halt switch on the console.
- **11/20:** manual deposit on the console switches (see §3).

On HALT, control falls to **ODT** — the `@` prompt behaving like the real
M9312/KD11-F console: `/` examine, `\` deposit, `G` go, octal addresses only
(spec §9). On the 11/70/94 the console first shows the `^ address` display
(the halted PC), matching the 11/70 front-panel behavior (§13) —
`pdp11/control/front_panel.py` emits `^nnnnnn` when `profile.has_mmu`.
With `--debug` (M7) the HALT shell is the extended debugger (`dbg>` prompt,
`pdp11/control/debugger.py`): breakpoints, watchpoints, single-step with
disassembly, register/MMU/interrupt/device/container dumps, and §14 perf
counters — see docs/user-manual.md §4 for the command list.

The console output goes to the selected terminal frontend (M7, spec §8):
`--console vt100` (default, real VT100 escape-sequence state machine),
`vt52`, `la36` (DECwriter hardcopy — lines print on LF/FF, not on a screen),
`odt` (plain text), or `4010` (Tektronix graphics terminal in a window). All are 7-bit ASCII devices; host keys with no 7-bit
equivalent are dropped with a debug-log note (§8).

## 3. The 11/20 bin-load ritual (operator's writeup, spec §13)

The PDP-11/20 predates boot ROMs: at power-on the CPU starts at 000000 with
RAM clear, and the operator loaded a bootstrap **by hand on the console
switches**. The ritual, as documented for the original machine:

1. Set the console switch register to the first bootstrap word's address
   (000000) and its value; press **LOAD ADRS**, then **EXAM/DEPOSIT** to
   store each word in sequence.
2. The standard entry was a short absolute loader keyed in word by word
   (the famous "toggle-in" binary loader, typically ~10–20 words), ending
   with the start address in the switches and **START**.
3. The loader then read the real bootstrap (paper tape via PC11, or the
   RK05/RX01 boot block) into high memory and jumped to it.

In eleven13 the equivalent is: deposit the loader words through ODT
(`@` prompt, `\` deposit) or auto-load from a script file with the 11/20
profile; the emulator starts at 000000 exactly as the real machine did.
`pdp11/control/rom_loader.py` (M2/M3) additionally supports real M9312 PROM
images for the ROM-boot machines.

## 4. Boot targets by acceptance criterion (spec §11)

| Machine | Boot target | Image |
|---|---|---|
| 11/03 | RT-11 | RX01 (`--disk F --boot rx`), RK05 (`--rk F --boot rk`) or RL02 (`--rl F --boot rl`) |
| 11/20 | RT-11 | RK05 (`--rk F --boot rk`) |
| 11/70 | RSX-11D, Unix, RT-11 | RP06 (`--rp F --boot rp`) or RL02 (`--rl F --boot rl`); recipes below. RSTS/E and RSX-11M have not been tried |
| 11/94 | RT-11 | RX01 (`--disk F --boot rx`) or RL02 (`--rl F --boot rl`) |

### Systems that have been run on the 11/70

None of these images is in the repository, except RT-11's. The Unix ones are on
<https://www.tuhs.org>. An `--rp` or `--rl` file that does not exist is created
blank. The 11/70 has 4 MB by default. Unix V7 does not run with more than 2 MB,
on SIMH either, and RSX-11D and RT-11 V5.3 start much sooner with
`--memory 400000` (256 KB; the number is octal words).

| System | Command | At the console |
|---|---|---|
| RT-11 V5.3, automatic installation | `--rl system.rl02 --rl blank.rl02 --boot rl` | Answer the questions; it builds the working system on the second disk |
| RSX-11D V6.2, generation from tape | `--rp new.dsk --tu rsx11d.tap --boot mm` | Disk `RP06`, Return, `NO`, `NO`, `YES`, `YES`. When it is done: Ctrl-C, `DMO DB0:`, then Ctrl-C, `SAV` |
| RSX-11D V6.2, the generated disk | `--rp new.dsk --boot rp` | Ctrl-C for the `MCR>` prompt |
| Unix V6 | `--rl v6.rl02 --boot rl` | `unix` at the boot prompt |
| Unix V7, installation from tape | `--memory 1000000 --rp v7.dsk --tu v7.tap --boot mm` | See below |
| 2.9BSD | `--rl bsd29.rl02 --boot rl` | `boot`, then `rl(0,0)rlunix` |
| 2.11BSD, installation from tape | `--memory 4000000 --rp bsd211.dsk --tape 211bsd.tap --boot mt` | See below |

**Unix V7.** At the `:` prompt run `ht(0,3)` (file system size `5000`, file
system `hp(0,0)`), then `ht(0,4)` (tape `ht(0,5)`, disk `hp(0,0)`, Return), then
`hp(0,0)hphtunix`. Type `STTY -LCASE` at the `#`. The tape boots from a TU45
only: from a TM11 its loader stops with "Can't load 0 files" on an 11/70, on SIMH
as well.

**2.11BSD.** At the `:` prompt run `tm(0,1)` to label `xp(0,0)`: `D`, then `m`,
`p` and `n` for 8 partitions, and `s` for each of these, then `w`:

| Partition | Offset | Size | Type |
|---|---|---|---|
| a | 0 | 16720 | 2.11BSD |
| b | 16720 | 8360 | swap |
| g | 25080 | 315590 | 2.11BSD |

Then `tm(0,2)` makes the file system on `xp(0,0)`, `tm(0,3)` restores it (tape
`tm(0,5)`, disk `xp(0,0)`), and `xp(0,0)unix` starts it. At the `#`,
`dd if=/mdec/hpuboot of=/dev/rxp0a count=1` makes the disk bootable. The
distribution's setup manual, section 2.1.6, tells how to unpack `/usr`; that
takes about 25 minutes under pypy3. For multi-user operation, `/etc/fstab` must
name `/dev/xp0a`, `/dev/xp0b` and `/dev/xp0g` instead of the `ra0` partitions.
Stop the system with `halt`: closing eleven13 while it runs damages the file
system, and after `fsck` has repaired a mounted root the machine must be booted
again at once.

Disk/tape images are read from the SIMH-compatible containers of spec §16
(RK05 raw 512-byte sectors; RX01 raw 128-byte sectors; RP and RM packs raw
512-byte sectors; SIMH `.tap` magtape; PC11 `.pt`/raw). If SIMH can read
it, eleven13 can too — that is the interop test (spec §11.10).
