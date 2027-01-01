# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
Tests of the BCPL compiler in bcpl/. The compiler runs on this computer, through
bootstrap.py, and in the slow tests also on emulated machines that run RT-11.
"""

from __future__ import annotations

import math
import random
import shutil
import sys
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "bcpl"))

import build  # noqa: E402
from bootstrap import run  # noqa: E402
from rt11disk import DiskError, Rt11Disk, is_binary, text_to_rt11  # noqa: E402

from pdp11.tests.cpu_golden import fp_value  # noqa: E402

PROGRAMS = Path(__file__).parent / "bcpl"


@pytest.fixture(scope="module")
def floppy() -> Rt11Disk:
    return Rt11Disk(ROOT / "bcpl" / "bcpl.rx01")


@pytest.fixture
def directory(tmp_path: Path, floppy: Rt11Disk) -> Path:
    """The sources, the test programs and the run time system in one place."""
    folders = [build.HERE, build.HERE / "demos", PROGRAMS]
    for path in (p for folder in folders for p in folder.glob("*.BCP")):
        shutil.copyfile(path, tmp_path / path.name)
    for name in ["BCPLRT.SAV", "BCPLFP.SAV"]:
        (tmp_path / name).write_bytes(floppy.get(name))
    return tmp_path


def errors(directory: Path, *lines: str) -> str:
    """What the compiler says about a program with these lines after its GET."""
    (directory / "BAD.BCP").write_text("\n".join(['GET "LIBHDR"', *lines]) + "\n")
    return run(directory, ["BCPL.BCP"], ["BAD"])[1]


# -- disk images ---------------------------------------------------------------

def test_disk_put_get_delete(tmp_path: Path) -> None:
    disk = Rt11Disk.new_rx01(tmp_path / "a.rx01")
    free = disk.free_blocks()
    contents = {f"F{n}.DAT": bytes([n]) * (512 * n) for n in range(1, 8)}
    for name, content in contents.items():
        disk.put(name, content)
    disk.delete("F3.DAT")
    disk.delete("F4.DAT")
    disk.put("NEW.DAT", b"N" * 7 * 512)          # fits only in both holes together
    disk.save()
    again = Rt11Disk(disk.path)
    assert again.get("NEW.DAT") == b"N" * 7 * 512
    assert all(again.get(n) == contents[n] for n in contents if n not in ("F3.DAT", "F4.DAT"))
    assert again.free_blocks() == free - sum(range(1, 8))
    with pytest.raises(DiskError):
        again.put("BIG.DAT", bytes(600 * 512))


def test_floppy_is_up_to_date(floppy: Rt11Disk, directory: Path) -> None:
    """After a change to a source, run bcpl/build.py."""
    for name in ["BCPL", *build.DEMOS]:
        build.compile_here(directory, build.command_line(name))
    for name in floppy.files():
        if name in ("BCPLRT.SAV", "BCPLFP.SAV"):
            continue                             # test_build_makes_the_floppy
        path = directory / name if (directory / name).exists() else build.HERE / name
        content = path.read_bytes()
        expected = content if is_binary(name) else text_to_rt11(content)
        assert floppy.get(name).rstrip(b"\0") == expected.rstrip(b"\0"), name


# -- error messages --------------------------------------------------------------

@pytest.mark.parametrize("lines, number, message", [
    (["LET START() BE", "$( LET A = 1", "   FOO := 3", "$)"], 4, "FOO"),
    (["LET START() BE", "$( 5 := 1", "$)"], 3, ""),
    (["LET START() BE", '$( WRITES("hi)', "$)"], 3, ""),
    (["LET START() BE", '$( WRITES("hi"', "   NEWLINE()", "$)"], 4, ""),
    (["LET START() BE", "$( LET A = 1", "   LET F() = A", "   WRITEN(F())", "$)"], 4, "A"),
])
def test_errors_name_the_line(directory: Path, lines: list[str], number: int,
                              message: str) -> None:
    said = errors(directory, *lines)
    assert str(number) in said and message in said, said
    assert not (directory / "BAD.SAV").exists()


# -- on the emulated machines ------------------------------------------------------

@pytest.mark.slow
@pytest.mark.parametrize("machine", ["11/03", "11/20", "11/70", "11/94"])
def test_programs_run(directory: Path, machine: str) -> None:
    names = ["LANG", "JUMPS", "FAULTS"]
    for name in names:
        build.compile_here(directory, name)
    files = {f"{n}.SAV": (directory / f"{n}.SAV").read_bytes() for n in names}
    rt11 = build.Rt11(directory, [], machine, files)

    # RT-11 begins a new line after 80 characters.
    expected = run(directory, ["LANG.BCP"], [])[1]
    assert rt11.command("RUN LANG").replace("\n", "") == expected.replace("\n", "")
    assert rt11.command("RUN JUMPS").strip() == "+" * 24 + "\nAll done"
    for key, message in [("1", "Out of memory for the stack"), ("2", "Division by zero"),
                         ("3", "my own message"), ("4", "Undefined global 234")]:
        rt11.command("RUN FAULTS", until="Which? ")
        assert rt11.command(key).strip() == "?BCPL-F-" + message


def interrupts_everywhere(rt11: build.Rt11) -> None:
    """After each instruction, overwrite the two words below the stack pointer, as an
    interrupt would. A program must not have anything there."""
    step, ram, state = rt11.board.cpu.step, rt11.board.ram, rt11.board.cpu.state

    def step_and_overwrite() -> None:
        step()
        if state.psw.value & 0o340 == 0:
            ram.write_word(state.R[6] - 2, 0o123457)
            ram.write_word(state.R[6] - 4, 0o123457)

    rt11.board.cpu.step = step_and_overwrite  # type: ignore[method-assign]


@pytest.mark.slow
def test_interrupts_do_no_harm(directory: Path) -> None:
    for name in ["LANG", "JUMPS"]:
        build.compile_here(directory, name)
    rt11 = build.Rt11(directory, [], files={
        f"{n}.SAV": (directory / f"{n}.SAV").read_bytes() for n in ["LANG", "JUMPS"]})
    expected = rt11.command("RUN LANG")
    interrupts_everywhere(rt11)
    assert rt11.command("RUN LANG") == expected
    assert rt11.command("RUN JUMPS", millions=5).strip() == "+" * 24 + "\nAll done"


@pytest.mark.slow
def test_compiler_runs_on_the_11_03(directory: Path, floppy: Rt11Disk) -> None:
    disk = Rt11Disk(floppy.path)
    disk.path = directory / "bcpl.rx01"
    disk.put("JUMPS.BCP", text_to_rt11((PROGRAMS / "JUMPS.BCP").read_bytes()))
    disk.save()
    build.compile_here(directory, "JUMPS")
    rt11 = build.Rt11(directory, [disk.path])
    rt11.command("RUN DX0:BCPL DX0:JUMPS")
    assert Rt11Disk(disk.path).get("JUMPS.SAV") == (directory / "JUMPS.SAV").read_bytes()
    assert "All done" in rt11.command("RUN DX0:JUMPS")


@pytest.mark.slow
def test_compiler_on_the_system_disk(directory: Path, floppy: Rt11Disk) -> None:
    """It finds LIBHDR and BCPLRT there for a source on another disk."""
    disk = Rt11Disk.new_rx01(directory / "work.rx01")
    disk.put("HELLO.BCP", floppy.get("HELLO.BCP"))
    disk.save()
    files = {name: floppy.get(name) for name in ["BCPL.SAV", "BCPLRT.SAV", "LIBHDR.BCP"]}
    rt11 = build.Rt11(directory, [disk.path], files=files)
    rt11.command("R BCPL", until="\n*")
    rt11.command("DX0:HELLO")
    assert Rt11Disk(disk.path).get("HELLO.SAV") == floppy.get("HELLO.SAV")


@pytest.mark.slow
def test_build_makes_the_floppy(tmp_path: Path, floppy: Rt11Disk) -> None:
    """Includes RT-11's MACRO, which assembles the run time system."""
    assert build.build(tmp_path).data == floppy.data


# -- real numbers ------------------------------------------------------------------

def nearest_real(x: Fraction) -> tuple[int, int] | None:
    """The two words of the real number nearest to x, or None if x is too large."""
    if not x:
        return 0, 0
    size = abs(x)
    exponent = size.numerator.bit_length() - size.denominator.bit_length()
    exponent += size >= Fraction(2) ** exponent          # now 1/2 <= size/2**exponent < 1
    bits = math.floor(size * Fraction(2) ** (24 - exponent) + Fraction(1, 2))
    if bits == 1 << 24:
        bits, exponent = bits >> 1, exponent + 1
    if exponent > 127:
        return None
    if exponent < -127:
        return 0, 0
    return (x < 0) << 15 | (exponent + 128) << 7 | bits >> 16 & 0o177, bits & 0o177777


def value(words: tuple[int, int]) -> Fraction:
    return fp_value(words[0] << 48 | words[1] << 32)


class RealNumbers:
    """Calls the arithmetic in a program that waits for input."""

    X, Y, Z, STACK, RETURN = 0o40000, 0o40004, 0o40010, 0o50000, 0o40020

    def __init__(self, rt11: build.Rt11) -> None:
        self.board = rt11.board

    def call(self, function: int, *arguments: tuple[int, int]) -> tuple[int, int]:
        """The result Z of global number function"""
        ram, state = self.board.ram, self.board.cpu.state
        at = [self.X, self.Y][:len(arguments)]
        for address, words in zip(at, arguments, strict=True):
            ram.write_word(address, words[0])
            ram.write_word(address + 2, words[1])
        pointers = [a >> 1 for a in [*at, self.Z]]
        for i, word in enumerate([self.RETURN, *pointers]):
            ram.write_word(self.STACK + 2 * i, word)
        state.R[6], state.R[7] = self.STACK, ram.read_word(0o1000 + 2 * function)
        state.load_psw(0o340)                            # no clock interrupts
        for _ in range(100_000):
            self.board.cpu.step()
            if state.R[7] == self.RETURN:
                assert state.R[6] == self.STACK + 2
                return ram.read_word(self.Z), ram.read_word(self.Z + 2)
        raise AssertionError("no return")


FUNCTIONS: list[tuple[int, Callable[[float], float], float, float]] = [
    (105, math.sqrt, 0, 1e6), (106, math.sin, -50, 50), (107, math.cos, -50, 50),
    (108, math.atan, -5, 5), (110, math.exp, -80, 80), (111, math.log, 1e-3, 1e4)]


@pytest.mark.slow
@pytest.mark.parametrize("machine", ["11/03", "11/20", "11/70"])   # FIS, neither, FP11
def test_real_numbers(directory: Path, machine: str) -> None:
    build.compile_here(directory, "REAL=REAL,BCPLFP.SAV")
    rt11 = build.Rt11(directory, [], machine,
                      {"REAL.SAV": (directory / "REAL.SAV").read_bytes()})
    assert rt11.command("RUN REAL", until="Number? ") == (PROGRAMS / "REAL.TXT").read_text()
    assert rt11.command(" -12.5E1", until="\nWait? ") == "-125.00"

    real, rng = RealNumbers(rt11), random.Random(1975)
    for _ in range(300):
        middle = rng.choice([128, rng.randint(30, 220)])
        x, y = ((rng.getrandbits(1) << 15 | (middle + rng.randint(-12, 12)) << 7
                 | rng.getrandbits(7), rng.choice([0, 0o177777, rng.getrandbits(16)]))
                for _ in "xy")
        a, b = value(x), value(y)
        for function, exact in [(100, a + b), (101, a - b), (102, a * b), (103, a / b)]:
            expected = nearest_real(exact)
            if expected is not None:
                assert real.call(function, x, y) == expected, (function, a, b)
    for function, exact_function, low, high in FUNCTIONS:
        for _ in range(40):
            argument = nearest_real(Fraction(rng.uniform(low, high)))
            assert argument is not None
            right = exact_function(float(value(argument)))
            error = float(value(real.call(function, argument))) - right
            assert abs(error) <= 2 * math.ldexp(1, math.frexp(right)[1] - 24), (function, right)
