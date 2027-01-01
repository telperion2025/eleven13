# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
Comparison of the Free Pascal port (pascal/) with this version.

Random machine states, with instructions in memory that suit the machine, are given to
both. Both execute the same number of instructions, and then their whole states must be
equal: registers, memory, memory management, devices and the clock's event queue. The
seed is fixed, so a failure repeats.

Skipped unless the port's test tools are built (`make -C pascal test-tools`; CI does it).
PASCAL_CASES sets the number of cases for each machine.
"""

from __future__ import annotations

import argparse
import filecmp
import json
import os
import pty
import random
import select
import shutil
import subprocess
import time
import tty
from array import array
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from pdp11.board import SystemBoard
from pdp11.control.snapshot import (
    _unpack_words,
    load_snapshot,
    restore_state,
    save_snapshot,
    snapshot_state,
)
from pdp11.cpu.mmu import MD_KER, MD_SUP, MD_USR, SPACE_D, SPACE_I, apr_index
from pdp11.graphics.terminal import TerminalFrontend
from pdp11.main import assemble, build_arg_parser
from pdp11.tests.test_rt11 import IMAGES, RK05_V4, RL02_V5, RX01_V4

BUILD = Path(__file__).parents[2] / "pascal" / "build"
LOCKSTEP = BUILD / "lockstep"
EMULATOR = BUILD / "eleven13-checked"
pytestmark = pytest.mark.skipif(not LOCKSTEP.exists(), reason="the Pascal port is not built")

CASES = int(os.environ.get("PASCAL_CASES", "600"))
SEED = int(os.environ.get("PASCAL_SEED", "11"))
RAM_WORDS = 0o10000
RAM_BYTES = 2 * RAM_WORDS
STEPS = 4
BOOT_PARTS, BOOT_PART_STEPS = 40, 20_000
WORD = 0o177777
MACHINES = ("11/03", "11/20", "11/70", "11/94")
DEVICE_WORDS = {                        # registers worth poking: RK, RX, RH, TM, clocks, console
    "11/03": (0o177400, 0o177170, 0o177560, 0o177546, 0o160100),
    "11/20": (0o177550, 0o177560, 0o177546, 0o177570, 0o177776),
    "11/70": (0o176700, 0o172520, 0o177560, 0o177740, 0o177570, 0o172300, 0o177572, 0o170200),
    "11/94": (0o177400, 0o174500, 0o177560, 0o177740, 0o172300, 0o177572, 0o170400),
}


class SilentTerminal(TerminalFrontend):
    def read(self) -> int | None:
        return None

    def write(self, byte: int) -> None:
        pass


def python_machine(arguments: list[str]) -> SystemBoard:
    options: argparse.Namespace = build_arg_parser().parse_args(arguments)
    return assemble(options, SilentTerminal())


def run(board: SystemBoard, steps: int) -> None:
    for _ in range(steps):
        if not board.cpu.state.halted:
            board.cpu.step()


class PascalMachine:
    """The port, as a process that takes a state and gives one back."""

    def __init__(self, arguments: list[str]) -> None:
        self.process = subprocess.Popen([LOCKSTEP, *arguments], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, text=True)

    def run(self, state: dict[str, Any], steps: int) -> dict[str, Any]:
        assert self.process.stdin is not None and self.process.stdout is not None
        self.process.stdin.write(f"{steps} {json.dumps(state)}\n")
        self.process.stdin.flush()
        answer = self.process.stdout.readline()
        assert answer, "the Pascal version has crashed"
        result: dict[str, Any] = json.loads(answer)
        return result

    def close(self) -> None:
        self.process.communicate()


def readable(state: dict[str, Any]) -> dict[str, Any]:
    """The state with memory as a list of words: compressed data may differ."""
    memory = {name: list(_unpack_words(state[name]["data"], state[name]["words"]))
              for name in ("ram", "rom") if state[name] is not None}
    return {**state, **memory}


def differences(python: Any, pascal: Any, path: str = "") -> Iterator[str]:
    if isinstance(python, dict) and isinstance(pascal, dict):
        for key in sorted(python.keys() | pascal.keys()):
            yield from differences(python.get(key, "nothing"), pascal.get(key, "nothing"),
                                   f"{path}.{key}")
    elif isinstance(python, list) and isinstance(pascal, list) and len(python) == len(pascal):
        for i, (left, right) in enumerate(zip(python, pascal, strict=True)):
            yield from differences(left, right, f"{path}[{i:o}]")
    elif python != pascal:
        numbers = isinstance(python, int) and isinstance(pascal, int)
        kind = "o" if numbers else ""
        yield f"{path}: {python:{kind}}, not {pascal:{kind}}"


# -- random machines -----------------------------------------------------------------------

def random_opcode(rng: random.Random, machine: str) -> int:
    kind = rng.randrange(20)
    if kind < 6:                                              # two operands
        return rng.choice([1, 2, 3, 4, 5, 6, 9, 10, 11, 12, 13, 14]) << 12 | rng.randrange(4096)
    if kind < 10:                                             # one operand
        return rng.choice([0, 0o100000]) | rng.randrange(0o5000, 0o7000)
    if kind == 10:                                            # branches
        return rng.choice([0, 0o100000]) | rng.randrange(0o400, 0o4000)
    if kind == 11:                                            # JMP to SWAB, JSR
        return rng.choice([rng.randrange(0o100, 0o400), 0o4000 | rng.randrange(0o1000)])
    if kind == 12:
        return rng.choice([rng.randrange(1, 0o10), 0o104000 | rng.randrange(0o1000), 0, 6, 2])
    if kind < 15:                                             # EIS, FIS, SOB
        return 0o070000 | rng.randrange(0o10000)
    if kind < 18 and machine in ("11/70", "11/94"):
        return 0o170000 | rng.randrange(0o10000)
    if machine == "11/94":
        return 0o076000 | rng.choice([0, 0o100]) | rng.randrange(0o20, 0o100)
    return rng.randrange(0o200000)


def random_address(rng: random.Random, machine: str) -> int:
    kind = rng.randrange(40)
    if kind == 0:
        return rng.randrange(0o200000)
    if kind == 1:
        return rng.choice(DEVICE_WORDS[machine]) + 2 * rng.randrange(8) & WORD
    if kind == 2:
        return rng.randrange(0o1000)
    if kind == 3:
        return rng.randrange(RAM_BYTES)
    return rng.randrange(0o1000, RAM_BYTES - 0o100) & ~1


def random_psw(rng: random.Random, machine: str) -> int:
    psw = rng.randrange(16) | rng.choice([0, 0, 0o340, rng.randrange(8) << 5])
    if rng.randrange(20) == 0:
        psw |= 0o20
    if machine in ("11/70", "11/94"):
        mode, previous = rng.choice([0, 0, 0, 1, 3]), rng.choice([0, 1, 3])
        psw |= mode << 14 | previous << 12 | rng.choice([0, 0o4000])
        if machine == "11/94" and rng.randrange(8) == 0:
            psw |= 0o400                                      # interrupted CIS instruction
    return psw


def randomise_mmu(rng: random.Random, board: SystemBoard) -> None:
    mmu = board.mmu
    assert mmu is not None
    enabled = rng.randrange(2)
    for space in (SPACE_I, SPACE_D):
        for mode in (MD_KER, MD_SUP, MD_USR):
            for page in range(8):
                index = apr_index(space, mode, page)
                access = rng.choice([6, 6, 6, 6, 6, 4, 2, 5, 1, 0])
                length = rng.choice([0o177, 0o177, 0o177, rng.randrange(128)]) << 8
                down = 0
                if rng.randrange(10) == 0:
                    down, length = 0o10, rng.choice([0, rng.randrange(128)]) << 8
                mmu.pdr[index] = access | down | length
                mmu.par[index] = rng.choice([0, 0, rng.randrange(RAM_BYTES // 64)])
                if page == 7:
                    mmu.par[index] = 0o177600
    mmu.mmr0 = enabled | (0o1000 if board.profile.key == "11/70" and rng.randrange(4) == 0 else 0)
    mmu.mmr3 = rng.randrange(8) | 0o20


def packed_decimal(rng: random.Random, size: int) -> bytes:
    digits = [rng.randrange(10) for _ in range(2 * size - 1)] + [rng.choice([12, 13, 15])]
    return bytes(digits[i] << 4 | digits[i + 1] for i in range(0, 2 * size, 2))


def randomise(rng: random.Random, board: SystemBoard, machine: str) -> None:
    ram = array("H", (rng.randrange(0o200000) for _ in range(RAM_WORDS)))
    for vector in range(0, 0o400, 4):                         # handlers in memory
        ram[vector // 2] = rng.randrange(0o1000, RAM_BYTES) & ~1
        ram[vector // 2 + 1] = random_psw(rng, machine) & ~0o20
    for i in range(0o400, RAM_WORDS, 3):                      # pointers for the indirect modes
        ram[i] = random_address(rng, machine)
    start = rng.randrange(0o1000, RAM_BYTES - 0o200) & ~1
    for i in range(24):
        ram[start // 2 + i] = random_opcode(rng, machine) if i % 3 != 2 \
            else random_address(rng, machine)
    state = board.cpu.state
    registers = [random_address(rng, machine) for _ in range(6)]
    if ram[start // 2] & 0o177000 == 0o076000:                # CIS: descriptors and strings
        text = bytearray(ram.tobytes())
        for at in range(0o4000, RAM_BYTES, 16):
            text[at:at + 16] = rng.choice([
                packed_decimal(rng, 16), bytes(rng.randrange(0o60, 0o72) for _ in range(16)),
                packed_decimal(rng, 4) * 4])
        ram = array("H", bytes(text))
        registers = [rng.randrange(9) << 12 & 0o70000 | rng.randrange(1, 32) if i % 2 == 0
                     else rng.randrange(0o4000, RAM_BYTES - 0o100) for i in range(6)]
        for i in range(1, 7, 2):
            ram[start // 2 + i] = rng.randrange(0o4000, RAM_BYTES - 0o200) & ~1
        for i in range(0o4000 // 2, RAM_WORDS, 8):            # descriptors in memory too
            if rng.randrange(3) == 0:
                ram[i:i + 2] = array("H", registers[2:4])
    board.ram.data = ram
    state.R = array("H", [*registers, random_address(rng, machine) & ~1, start])
    state.sps = array("H", (random_address(rng, machine) & ~1 for _ in range(4)))
    state.other_set = array("H", (random_address(rng, machine) for _ in range(6)))
    state.psw.value = random_psw(rng, machine)
    if board.profile.has_mmu:
        randomise_mmu(rng, board)
        state.fp.ac = [rng.choice([0, rng.getrandbits(64), rng.getrandbits(62) | 0o34 << 57])
                       for _ in range(6)]
        state.fp.fps = rng.choice([0, 0o200, 0o300, 0o140, rng.randrange(0o200000)]) & 0o147757
        state.stack_limit = rng.choice([0, 0, 0, 0o1000]) if machine == "11/70" else 0


@pytest.mark.parametrize("machine", MACHINES)
def test_lockstep(machine: str) -> None:
    rng = random.Random(f"{SEED} {machine}")
    arguments = ["--machine", machine, "--memory", f"{RAM_WORDS:o}"]
    board = python_machine(arguments)
    fresh = snapshot_state(board)
    pascal = PascalMachine(arguments)
    failures: list[str] = []
    dropped = 0
    for case in range(CASES):
        restore_state(board, fresh)
        randomise(rng, board, machine)
        before = snapshot_state(board)
        pc = board.cpu.state.R[7]
        words = [f"{word:06o}" for word in board.ram.data[pc // 2:pc // 2 + 6]]
        try:
            run(board, STEPS)
        except (ArithmeticError, IndexError):       # decimal strings this version cannot take
            dropped += 1
            continue
        found = list(differences(readable(snapshot_state(board)),
                                 readable(pascal.run(before, STEPS))))
        if found:
            failures.append(f"case {case}, code {' '.join(words)}: " + "; ".join(found[:6]))
            if len(failures) == 10:
                break
    pascal.close()
    assert not failures, "Python and Pascal differ:\n" + "\n".join(failures)
    assert dropped < CASES // 50


# -- controllers ---------------------------------------------------------------------------

RP06_BYTES = 815 * 19 * 22 * 512
CONTROLLERS = {                                 # machine and media -> registers to poke
    "11/03 rx rk rl": ((0o177170, 2), (0o177400, 8), (0o174400, 5)),
    "11/20 pt rk tape": ((0o177550, 4), (0o177400, 8), (0o172520, 6), (0o177546, 1)),
    "11/20 vt11": ((0o172000, 4),),
    "11/70 rp tape": ((0o176700, 22), (0o176700, 5), (0o172520, 6), (0o172540, 3)),
    "11/70 rp tu": ((0o176700, 22), (0o172440, 16), (0o172440, 5), (0o172540, 3)),
    "11/94 rk rl": ((0o177400, 8), (0o174400, 5), (0o160100, 4), (0o177560, 4)),
}
RTI_HANDLER, TRANSFER_BUFFER = 0o700, 0o4000


def tap_file(rng: random.Random) -> bytes:
    data = b""
    for _ in range(40):
        record = rng.randbytes(rng.choice([80, 512, 513]))
        length = len(record).to_bytes(4, "little")
        data += length + record + b"\0" * (len(record) % 2) + length
        data += bytes(4) * rng.choice([0, 0, 0, 0, 1])
    return data + bytes(8)


def media_arguments(media: list[str], directory: Path, seed: str) -> list[str]:
    rng = random.Random(seed)
    directory.mkdir()
    sizes = {"rx": 77 * 26 * 128, "rk": 203 * 2 * 12 * 512, "rl": 512 * 2 * 40 * 256,
             "rp": RP06_BYTES, "pt": 300}
    options = {"rx": "--disk", "pt": "--papertape"}
    arguments: list[str] = []
    for name in media:
        if name == "vt11":                      # not a medium: the display is an option
            arguments.append("--vt11")
            continue
        path = directory / name
        if name in sizes:
            path.write_bytes(rng.randbytes(min(sizes[name], 300_000)))
            os.truncate(path, sizes[name])
        else:
            path = path.with_suffix(".tap")
            path.write_bytes(tap_file(rng))
        arguments += [options.get(name, "--" + name), str(path)]
    return arguments


def controller_program(rng: random.Random, registers: tuple[tuple[int, int], ...]) -> list[int]:
    """Write to a controller's registers as a driver might, start it, and count."""
    base, count = rng.choice(registers)
    code: list[int] = []
    for _ in range(rng.randrange(3, 12)):
        register = base + 2 * rng.randrange(count)
        value = rng.choice([
            rng.randrange(0o100), rng.randrange(0o100) | 1, rng.randrange(0o200) | 0o101,
            -rng.randrange(1, 600) & WORD, rng.randrange(TRANSFER_BUFFER, RAM_BYTES // 2) & ~1,
            rng.randrange(0o200000), rng.randrange(16) << 8 | rng.randrange(0o40), 0o40, 0])
        if rng.randrange(8) == 0:
            code += [0o105737, register + rng.randrange(2)]             # TSTB @#register
        elif rng.randrange(12) == 0:
            code += [0o112737, value, register + rng.randrange(2)]      # MOVB #value,@#register
        elif rng.randrange(6) == 0:
            code += [0o013704, register]                                # MOV @#register,R4
        else:
            code += [0o012737, value, register]                         # MOV #value,@#register
    return [*code, 0o005200, 0o000776]                                  # INC R0, BR .-2


@pytest.mark.parametrize("setup", CONTROLLERS)
def test_controllers(tmp_path: Path, setup: str) -> None:
    machine, *media = setup.split()
    rng = random.Random(f"{SEED} {setup}")
    arguments = ["--machine", machine, "--memory", f"{RAM_WORDS:o}"]
    ours, theirs = (media_arguments(media, tmp_path / name, setup) for name in ("python", "pascal"))
    board = python_machine([*arguments, *ours])
    pascal = PascalMachine([*arguments, *theirs])
    fresh = snapshot_state(board)
    for case in range(CASES // 2):
        if rng.randrange(4) == 0:               # otherwise go on from where the last one ended
            restore_state(board, fresh)
        ram = board.ram.data
        for vector in range(0, 0o400, 4):
            ram[vector // 2:vector // 2 + 2] = array("H", [RTI_HANDLER, 0o340])
        ram[RTI_HANDLER // 2] = 0o2
        program = controller_program(rng, CONTROLLERS[setup])
        ram[0o1000 // 2:0o1000 // 2 + len(program)] = array("H", program)
        for i in range(TRANSFER_BUFFER // 2, TRANSFER_BUFFER // 2 + 16):
            ram[i] = rng.choice([0, i, rng.randrange(0o200000)])
        state = board.cpu.state
        state.R[6], state.R[7], state.halted, state.waiting = 0o600, 0o1000, False, False
        state.trap_requests, state.psw.value = 0, rng.choice([0, 0o340])
        before = snapshot_state(board)
        steps = rng.choice([20, 100, 400, 4000])
        run(board, steps)
        found = [line for line in differences(readable(snapshot_state(board)),
                                              readable(pascal.run(before, steps)))
                 if "_path" not in line]
        words = " ".join(f"{word:o}" for word in program)
        assert not found, f"case {case}, {steps} steps, code {words}: " + "; ".join(found[:8])
    pascal.close()
    for path in (tmp_path / "python").iterdir():
        assert filecmp.cmp(path, tmp_path / "pascal" / path.name, shallow=False), path.name


# -- RT-11 ---------------------------------------------------------------------------------

BOOTS = [("11/03", "rx"), ("11/03", "rk"), ("11/20", "rk"), ("11/70", "rk"), ("11/70", "rl"),
         ("11/94", "rl")]
IMAGE_OF = {"rx": RX01_V4, "rk": RK05_V4, "rl": RL02_V5}
OPTION_OF = {"rx": "--disk", "rk": "--rk", "rl": "--rl"}


def boot_arguments(machine: str, device: str, disk: Path) -> list[str]:
    shutil.copyfile(IMAGES / IMAGE_OF[device], disk)
    memory = ["--memory", "400000"] if machine in ("11/70", "11/94") else []
    return ["--machine", machine, *memory, OPTION_OF[device], str(disk), "--boot", device]


@pytest.mark.slow
@pytest.mark.parametrize(("machine", "device"), BOOTS)
def test_the_same_boot(tmp_path: Path, machine: str, device: str) -> None:
    """Both versions boot a disk from the same state, and are compared on the way: the
    devices do the same things at the same bus cycles."""
    board = python_machine(boot_arguments(machine, device, tmp_path / "python.dsk"))
    pascal = PascalMachine(boot_arguments(machine, device, tmp_path / "pascal.dsk"))
    theirs = snapshot_state(board)
    for part in range(BOOT_PARTS):
        run(board, BOOT_PART_STEPS)
        theirs = pascal.run(theirs, BOOT_PART_STEPS)
        found = [line for line in differences(readable(snapshot_state(board)), readable(theirs))
                 if "_path" not in line]
        assert not found, f"part {part}, PC {board.cpu.state.R[7]:o}: " + "; ".join(found[:10])
    pascal.close()
    assert (tmp_path / "python.dsk").read_bytes() == (tmp_path / "pascal.dsk").read_bytes()


class Console:
    """The emulator itself, on a pseudo-terminal as a person has it."""

    def __init__(self, arguments: list[str]) -> None:
        self.master, slave = pty.openpty()
        self.process = subprocess.Popen([EMULATOR, *arguments], stdin=slave, stdout=slave,
                                        stderr=slave, start_new_session=True)
        os.close(slave)

    def run_until(self, text: str, seconds: float = 60) -> str:
        output = ""
        end = time.monotonic() + seconds
        while text not in output:
            ready = select.select([self.master], [], [], max(0, end - time.monotonic()))[0]
            assert ready, f"{text!r} never appeared; console: {output!r}"
            output += os.read(self.master, 4096).decode("latin-1").replace("\r", "")
        return output

    def command(self, line: str) -> str:
        os.write(self.master, line.encode() + b"\r")
        return self.run_until("\n.")

    def close(self) -> None:
        self.process.terminate()
        self.process.wait()
        os.close(self.master)


@pytest.mark.slow
def test_rt11_v4_writes_files(tmp_path: Path) -> None:
    rt11 = Console(boot_arguments("11/03", "rx", tmp_path / "system.dsk"))
    try:
        rt11.run_until("D 56=0\n\n.")
        rt11.command("COPY V4USER.TXT COPY.TXT")
        assert "COPY  .TXT" in rt11.command("DIR *.TXT")
        assert "Welcome to RT-11 Version 4" in rt11.command("TYPE COPY.TXT")
    finally:
        rt11.close()


@pytest.mark.slow
@pytest.mark.parametrize("machine", ["11/03", "11/70", "11/94"])
def test_rt11_v5(tmp_path: Path, machine: str) -> None:
    rt11 = Console(boot_arguments(machine, "rl", tmp_path / "system.dsk"))
    try:
        rt11.run_until("Welcome to RT-11 V5.3")
    finally:
        rt11.close()


@pytest.mark.slow
@pytest.mark.parametrize("machine", ["11/03", "11/70"])
def test_the_clock_is_right_while_rt11_waits(tmp_path: Path, machine: str) -> None:
    rt11 = Console(boot_arguments(machine, "rk", tmp_path / "system.dsk"))
    try:
        rt11.run_until("D 56=0\n\n.")
        rt11.command("TIME 12:00:00")
        time.sleep(4)
        assert "12:00:03" <= rt11.command("TIME").split()[1] <= "12:00:06"
    finally:
        rt11.close()


@pytest.mark.slow
def test_stop_save_and_go_on(tmp_path: Path) -> None:
    disk, snapshot = tmp_path / "system.dsk", str(tmp_path / "snapshot.json")
    arguments = boot_arguments("11/20", "rk", disk)
    rt11 = Console([*arguments, "--save", snapshot])
    try:
        rt11.run_until("D 56=0\n\n.")
        os.write(rt11.master, b"SHOW CON")
        rt11.run_until("SHOW CON")
        os.write(rt11.master, b"lost\x05")              # Ctrl-E in the middle of a command
        rt11.run_until("@")
        os.write(rt11.master, b"Q\r")
        assert rt11.process.wait(30) == 0
    finally:
        rt11.close()
    del arguments[-2:]                                  # --boot
    rt11 = Console([*arguments, "--restore", snapshot])
    try:
        rt11.run_until("@")
        os.write(rt11.master, b"P\r")
        rt11.command("\x15")                            # Ctrl-U: whatever was read in time
        assert "PDP 11/15,20 Processor" in rt11.command("SHOW CONFIG")
    finally:
        rt11.close()


@pytest.mark.parametrize(("console", "expected"), [("vt100", b"<>"), ("raw", b"<\0\x7f>")])
def test_console_raw_passes_every_character(console: str, expected: bytes) -> None:
    wait = [0o105737, 0o177564, 0o100375]               # TSTB @#XCSR, BPL .-4
    program = [word for byte in b"<\0\x7f>" for word in (*wait, 0o112737, byte, 0o177566)]
    deposits = "".join(f"{0o1000 + 2 * i:o}\\\n{word:o}\n"
                       for i, word in enumerate([*program, *wait, 0]))
    result = subprocess.run([EMULATOR, "--machine", "11/20", "--console", console],
                            input=f"{deposits}G1000\nQ\n".encode(), capture_output=True, check=True)
    assert expected in result.stdout


def test_second_line(tmp_path: Path) -> None:
    """The PDP-11 sends back what arrives on the line at 176500."""
    master, slave = pty.openpty()
    tty.setraw(slave)
    program = [0o105737, 0o176500, 0o100375, 0o113700, 0o176502,     # TSTB, BPL, MOVB to R0
               0o110037, 0o176506, 0o000770]                         # MOVB from R0, BR
    deposits = "".join(f"{0o1000 + 2 * i:o}\\\r{word:o}\r" for i, word in enumerate(program))
    pdp11 = Console(["--machine", "11/20", "--line2", os.ttyname(slave)])
    try:
        os.write(pdp11.master, f"{deposits}G1000\r".encode())
        pdp11.run_until("G1000")
        echo = b""
        os.write(master, b"4010\0\x7f")
        while len(echo) < 6:
            assert select.select([master], [], [], 30)[0], echo
            echo += os.read(master, 100)
        assert echo == b"4010\0\x7f"
    finally:
        pdp11.close()
        os.close(master)
        os.close(slave)


@pytest.mark.slow
def test_ends_when_the_terminal_goes_away(tmp_path: Path) -> None:
    rt11 = Console(boot_arguments("11/20", "rk", tmp_path / "system.dsk"))
    try:
        rt11.run_until("D 56=0\n\n.")
    finally:
        os.close(rt11.master)
    try:
        assert rt11.process.wait(30) == 0
    finally:
        rt11.process.kill()


# -- snapshots -----------------------------------------------------------------------------

def test_snapshots_work_in_both_directions(tmp_path: Path) -> None:
    ours, theirs = tmp_path / "python.json", tmp_path / "pascal.json"
    arguments = ["--machine", "11/70", "--memory", f"{RAM_WORDS:o}"]
    subprocess.run([EMULATOR, *arguments, "--save", theirs], input=b"", check=True,
                   capture_output=True)
    board = python_machine(arguments)
    restore_state(board, load_snapshot(str(theirs)))
    assert board.cpu.state.halted
    save_snapshot(board, str(ours))
    subprocess.run([EMULATOR, *arguments, "--restore", ours, "--save", theirs], input=b"",
                   check=True, capture_output=True)
    assert not list(differences(readable(load_snapshot(str(ours))),
                                readable(load_snapshot(str(theirs)))))
