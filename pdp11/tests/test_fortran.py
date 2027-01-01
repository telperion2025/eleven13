# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
Tests of the FORTRAN compiler in fortran/, on emulated machines that run RT-11. The
expected output of each program in fortran/ next to this file is in its .TXT file.
"""

from __future__ import annotations

import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
sys.path[:0] = [str(ROOT / "bcpl"), str(ROOT / "fortran")]

import build_fortran  # noqa: E402
from build import Rt11  # noqa: E402
from rt11disk import Rt11Disk, text_to_rt11  # noqa: E402

from pdp11.tests.test_bcpl import interrupts_everywhere  # noqa: E402

PROGRAMS = Path(__file__).parent / "fortran"

# What to type at each READ from the terminal
INPUT = {"LANG": [], "FILES": [], "MORE": [""],
         "FORMS": ["12,2.5", "  7   1500", "3,,2*7 5", "'XY'", "FORTRAN IV"]}

pytestmark = pytest.mark.slow


@pytest.fixture(scope="module")
def floppy() -> Rt11Disk:
    return Rt11Disk(ROOT / "fortran" / "fortran.rx01")


@pytest.fixture(scope="module")
def programs(floppy: Rt11Disk) -> dict[str, bytes]:
    """The .OBJ and .SAV files of the test programs, made on the 11/03"""
    compiler, library = floppy.get("FORTRA.SAV"), floppy.get("FORLIB.OBJ")
    with ProcessPoolExecutor() as pool:
        objects = list(pool.map(build_fortran.compile_fortran, [compiler] * len(INPUT), INPUT,
                                [(PROGRAMS / f"{name}.FOR").read_bytes() for name in INPUT]))
        saves = list(pool.map(build_fortran.link, INPUT, objects, [library] * len(INPUT)))
    return {**{f"{n}.OBJ": o for n, o in zip(INPUT, objects, strict=True)},
            **{f"{n}.SAV": s for n, s in zip(INPUT, saves, strict=True)}}


@pytest.mark.parametrize("machine", ["11/03", "11/20", "11/70", "11/94"])
def test_programs_run(tmp_path: Path, programs: dict[str, bytes], machine: str) -> None:
    files = {name: content for name, content in programs.items() if name.endswith(".SAV")}
    rt11 = Rt11(tmp_path, [], machine, files)
    for name, lines in INPUT.items():
        # RT-11 keeps what is typed ahead until the program reads it.
        typed = "\r".join([f"RUN {name}", *lines])
        assert rt11.command(typed) == (PROGRAMS / f"{name}.TXT").read_text(), name


@pytest.mark.parametrize("machine", ["11/03", "11/20", "11/70", "11/94"])
def test_compiler_runs(tmp_path: Path, floppy: Rt11Disk, programs: dict[str, bytes],
                       machine: str) -> None:
    files = {"FORTRA.SAV": floppy.get("FORTRA.SAV"),
             **{f"{name}.FOR": text_to_rt11((PROGRAMS / f"{name}.FOR").read_bytes())
                for name in ["MORE", "ERRORS"]}}
    rt11 = Rt11(tmp_path, [], machine, files)
    assert rt11.command("FORTRAN MORE") == ""
    assert rt11.command("FORTRAN ERRORS") == (PROGRAMS / "ERRORS.TXT").read_text()
    disk = Rt11Disk(rt11.system)
    assert disk.get("MORE.OBJ") == programs["MORE.OBJ"]
    assert "ERRORS.OBJ" not in disk.files()


def test_interrupts_do_no_harm(tmp_path: Path, floppy: Rt11Disk,
                               programs: dict[str, bytes]) -> None:
    """The compiler and the library keep nothing where an interrupt may overwrite it."""
    files = {"FORTRA.SAV": floppy.get("FORTRA.SAV"), "FORMS.SAV": programs["FORMS.SAV"],
             "MORE.FOR": text_to_rt11((PROGRAMS / "MORE.FOR").read_bytes())}
    rt11 = Rt11(tmp_path, [], files=files)
    interrupts_everywhere(rt11)
    assert rt11.command("FORTRAN MORE") == ""
    assert Rt11Disk(rt11.system).get("MORE.OBJ") == programs["MORE.OBJ"]
    typed = "\r".join(["RUN FORMS", *INPUT["FORMS"]])
    assert rt11.command(typed) == (PROGRAMS / "FORMS.TXT").read_text()


def test_build_makes_the_floppy(tmp_path: Path, floppy: Rt11Disk) -> None:
    """After a change to a source, run fortran/build_fortran.py."""
    made = build_fortran.build(tmp_path)
    different = [name for name in made.files() if made.get(name) != floppy.get(name)]
    assert not different and made.data == floppy.data
