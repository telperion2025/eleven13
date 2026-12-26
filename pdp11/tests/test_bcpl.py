"""
Tests of the BCPL compiler in bcpl/. The compiler runs on this computer, through
bootstrap.py, and in the slow tests also on emulated machines that run RT-11.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "bcpl"))

import build  # noqa: E402
from bootstrap import run  # noqa: E402
from rt11disk import DiskError, Rt11Disk, is_binary, text_to_rt11  # noqa: E402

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
    (tmp_path / "BCPLRT.SAV").write_bytes(floppy.get("BCPLRT.SAV"))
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
        build.compile_here(directory, name)
    for name in floppy.files():
        if name == "BCPLRT.SAV":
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
