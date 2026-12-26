"""
Makes bcpl.rx01, the RT-11 floppy disk with the BCPL system, from its source.

    uv run python bcpl/build.py             about a minute
    uv run python bcpl/build.py --check     also let the emulated 11/03 compile the
                                            compiler, and compare (a few minutes)

The machine code part is assembled by RT-11's own MACRO on the emulated 11/03. The
rest is compiled by the compiler itself: bootstrap.py runs it from its source.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

from bootstrap import run  # noqa: E402
from rt11disk import Rt11Disk, is_binary, text_to_rt11  # noqa: E402

from pdp11.main import assemble, build_arg_parser  # noqa: E402
from pdp11.tests.test_console import ConsoleTerminal, FakeBackend  # noqa: E402

SYSTEM_DISK = HERE.parent / "images" / "RTV4RK.00"
SOURCES = ["BCPL.BCP", "BCPLB.BCP", "BLIB.BCP", "BCPLRT.MAC"]
DEMOS = ["HELLO", "QUEENS", "SPIRO", "SURF", "TREE"]


class Rt11:
    """An emulated machine that has booted a copy of the RT-11 V4 system disk, with
    files added to it, and that has floppy disks."""

    def __init__(self, directory: Path, floppies: list[Path], machine: str = "11/03",
                 files: dict[str, bytes] | None = None) -> None:
        self.system = directory / "system.rk05"
        shutil.copyfile(SYSTEM_DISK, self.system)
        disk = Rt11Disk(self.system)
        for name, content in (files or {}).items():
            disk.put(name, content)
        disk.save()
        arguments = ["--machine", machine, "--boot", "rk", "--rk", str(self.system)]
        for floppy in floppies:
            arguments += ["--disk", str(floppy)]
        self.backend = FakeBackend()
        self.board = assemble(build_arg_parser().parse_args(arguments),
                              ConsoleTerminal(self.backend))
        self.run_until("D 56=0\n\n.")

    def run_until(self, text: str, start: int = 0, millions: int = 20) -> str:
        """Run until the console shows text; the result is what it showed from start
        up to that text."""
        step = self.board.cpu.step
        for _ in range(millions * 200):
            for _ in range(5000):
                step()
            shown = bytes(b & 0o177 for b in self.backend.output[start:]).decode()
            shown = shown.replace("\r", "").replace("\0", "")
            if self.board.cpu.state.halted:
                raise RuntimeError(f"the machine halted: {shown}")
            if text in shown:
                return shown[:shown.index(text)]
        raise RuntimeError(f"{text!r} did not appear: {shown}")

    def command(self, line: str, until: str = "\n.", millions: int = 20) -> str:
        """Type a line, and return what the console shows before until, the next prompt."""
        start = len(self.backend.output)
        self.backend.input.extend(line.encode() + b"\r")
        return self.run_until(until, start, millions).partition("\n")[2]


def assemble_run_time_system(directory: Path) -> None:
    """BCPLRT.MAC -> BCPLRT.SAV, without the library"""
    source = {"BCPLRT.MAC": text_to_rt11((HERE / "BCPLRT.MAC").read_bytes())}
    rt11 = Rt11(directory, [], files=source)
    messages = rt11.command("MACRO BCPLRT") + rt11.command("LINK BCPLRT")
    if "ERRORS DETECTED:  0" not in messages:
        raise RuntimeError(messages)
    (directory / "BCPLRT.SAV").write_bytes(Rt11Disk(rt11.system).get("BCPLRT.SAV"))


def compile_here(directory: Path, line: str) -> str:
    """Run the compiler on this computer with an RT-11 command line, such as A=B."""
    code, messages = run(directory, ["BCPL.BCP"], [line])
    if code:
        raise RuntimeError(f"{line}: {messages}")
    return messages


def build(directory: Path) -> Rt11Disk:
    """Make everything in directory. The disk is not saved yet."""
    for path in [*HERE.glob("*.BCP"), *(HERE / "demos").glob("*.BCP")]:
        shutil.copyfile(path, directory / path.name)
    assemble_run_time_system(directory)
    compile_here(directory, "NEWRT=BLIB,BCPLRT.SAV")
    (directory / "NEWRT.SAV").replace(directory / "BCPLRT.SAV")
    for name in ["BCPL", *DEMOS]:
        compile_here(directory, name)
    disk = Rt11Disk.new_rx01(directory / "bcpl.rx01")
    for name in ["BCPL.SAV", "BCPLRT.SAV", "LIBHDR.BCP", "TEK.BCP",
                 *(f"{d}.{t}" for d in DEMOS for t in ("BCP", "SAV")), *SOURCES]:
        source = HERE / name if name in SOURCES else directory / name
        content = source.read_bytes()
        disk.put(name, content if is_binary(name) else text_to_rt11(content))
    return disk


def self_check(directory: Path, disk: Rt11Disk) -> bool:
    """Does the compiler, running on the 11/03, make the same compiler?"""
    disk.save()
    second = Rt11Disk.new_rx01(directory / "second.rx01")
    second.save()
    rt11 = Rt11(directory, [disk.path, second.path])
    print(rt11.command("RUN DX0:BCPL DX1:BCPL=DX0:BCPL", millions=200))
    return Rt11Disk(second.path).get("BCPL.SAV") == disk.get("BCPL.SAV")


def main() -> int:
    parser = argparse.ArgumentParser(description="Make bcpl.rx01 from the BCPL sources.")
    parser.add_argument("--check", action="store_true",
                        help="let the emulated 11/03 compile the compiler too, and compare")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as name:
        directory = Path(name)
        disk = build(directory)
        if args.check:
            if not self_check(directory, disk):
                print("The 11/03 made a different compiler", file=sys.stderr)
                return 1
            print("The 11/03 made the same compiler")
        (HERE / "bcpl.rx01").write_bytes(disk.data)
    print(f"bcpl.rx01: {disk.free_blocks()} free blocks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
