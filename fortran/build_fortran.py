# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
Makes fortran.rx01, the RT-11 floppy disk with the FORTRAN compiler, from its source.

    uv run python fortran/build_fortran.py

The compiler is written in BCPL, and the BCPL compiler runs on this computer to compile
it. The library is assembled by RT-11's own MACRO on the emulated 11/03, and the part of
it that is in FORTRAN is compiled there by the new compiler.
"""

from __future__ import annotations

import shutil
import struct
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "bcpl")]

from build import HERE as BCPL  # noqa: E402
from build import Rt11, assemble_program, compile_here  # noqa: E402
from rt11disk import Rt11Disk, text_to_rt11  # noqa: E402

# The modules of the library, and what each is assembled from
MODULES = {"FORIO": ["FORDEF", "FORIO"], "FORMTH": ["FORMT1", "FPMATH", "FORMT2"],
           "FOROPN": ["FORDEF", "FOROPN"], "FORREW": ["FORDEF", "FORREW"],
           **{name: [name] for name in ["FORABS", "FORMAX", "FORELE", "FORRAN", "FOREXI",
                                        "FORTIM", "FORSEC", "FORDAT", "FORTEK"]}}
DEMOS = ["ROOTS", "WAVE"]

# Words in the first block of a program, and a few of FORTRA's global variables
STATUS, TOP, OVERLAID = 0o44, 0o50, 0o1000
OVENTRY, OVBASE, OVBLOCK, OVSIZE = 230, 231, 232, 234


def word(program: bytearray, address: int) -> int:
    return int(struct.unpack_from("<H", program, address)[0])


def set_word(program: bytearray, address: int, value: int) -> None:
    struct.pack_into("<H", program, address, value)


def global_address(number: int) -> int:
    return 0o1000 + 2 * number


def end_of(program: bytearray) -> int:
    return word(program, TOP) + 2


def blocks(size: int) -> int:
    """size rounded up to whole blocks"""
    return -(-size // 512) * 512


def make_compiler(directory: Path) -> bytes:
    """FORTRA.SAV: the resident part, and then the overlays FORTR1 and FORTR2, which are
    compiled as continuations of it and use the same place in memory."""
    for path in [*BCPL.glob("*.BCP"), *HERE.glob("*.BCP")]:
        shutil.copyfile(path, directory / path.name)
    # Only the machine code of BCPL's library: the rest is in FORTRA, and is smaller.
    (directory / "BCPLRT.SAV").write_bytes(assemble_program("BCPLRT", [BCPL / "BCPLRT.MAC"]))
    compile_here(directory, "FORRES=FORTRA,BCPLRT.SAV")
    resident = bytearray((directory / "FORRES.SAV").read_bytes())
    base = blocks(end_of(resident))
    resident = resident[:end_of(resident)].ljust(base, b"\0")
    set_word(resident, TOP, base - 2)
    (directory / "FORRES.SAV").write_bytes(resident)

    overlays = []
    for name in ["FORTR1", "FORTR2"]:
        compile_here(directory, f"{name}={name},FORRES.SAV")
        program = bytearray((directory / f"{name}.SAV").read_bytes())
        if word(program, global_address(OVENTRY)) != base:
            raise RuntimeError(f"{name} does not begin with OVENTRY")
        overlays.append(program[base:end_of(program)].ljust(blocks(end_of(program) - base), b"\0"))
    size = max(len(overlay) for overlay in overlays)
    set_word(resident, global_address(OVENTRY), base)
    set_word(resident, global_address(OVBASE), base // 2)
    for i, overlay in enumerate(overlays):
        set_word(resident, global_address(OVBLOCK + i), (base + i * size) // 512)
        set_word(resident, global_address(OVSIZE + i), len(overlay) // 2)
    set_word(resident, TOP, base + size - 2)
    set_word(resident, STATUS, word(resident, STATUS) | OVERLAID)   # RT-11 keeps it open
    return bytes(resident + overlays[0].ljust(size, b"\0") + overlays[1])


def on_rt11(files: dict[str, bytes], commands: list[tuple[str, str]], result: str) -> bytes:
    """Give RT-11 commands, each with the prompt that follows it, and get a file."""
    with tempfile.TemporaryDirectory() as directory:
        rt11 = Rt11(Path(directory), [], files=files)
        shown = "".join(rt11.command(line, until, millions=200) for line, until in commands)
        disk = Rt11Disk(rt11.system)
        if "?" in shown or result not in disk.files():      # all messages begin with ?
            raise RuntimeError(shown)
        return disk.get(result)


def assemble_module(name: str) -> bytes:
    sources = {f"{part}.MAC": text_to_rt11((HERE / f"{part}.MAC").read_bytes())
               for part in MODULES[name]}
    return on_rt11(sources, [(f"MACRO/OBJECT:{name} {'+'.join(MODULES[name])}", "\n.")],
                   f"{name}.OBJ")


def compile_fortran(compiler: bytes, name: str, source: bytes) -> bytes:
    return on_rt11({"FORTRA.SAV": compiler, f"{name}.FOR": text_to_rt11(source)},
                   [(f"FORTRAN {name}", "\n.")], f"{name}.OBJ")


def make_library(objects: dict[str, bytes]) -> bytes:
    """LIBR is left waiting at its prompt: the library is closed by then, and the console
    takes the CTRL/C that would end LIBR as its BREAK key."""
    names = list(objects)
    commands = [("R LIBR", "\n*")]
    for i in range(0, len(names), 4):
        old = [] if i == 0 else ["FORLIB"]
        commands.append((f"FORLIB={','.join([*old, *names[i:i + 4]])}", "\n*"))
    return on_rt11({f"{name}.OBJ": content for name, content in objects.items()},
                   commands, "FORLIB.OBJ")


def link(name: str, program: bytes, library: bytes) -> bytes:
    return on_rt11({f"{name}.OBJ": program, "FORLIB.OBJ": library},
                   [(f"LINK {name},FORLIB", "\n.")], f"{name}.SAV")


def build(directory: Path) -> Rt11Disk:
    """Make everything. The disk is not saved yet."""
    compiler = make_compiler(directory)
    programs = {path.stem: path.read_bytes()
                for path in [HERE / "FORTCS.FOR", *(HERE / "demos" / f"{d}.FOR" for d in DEMOS)]}
    with ProcessPoolExecutor() as pool:
        modules = pool.map(assemble_module, MODULES)
        compiled = pool.map(compile_fortran, [compiler] * len(programs), programs,
                            programs.values())
        objects = dict(zip(MODULES, modules, strict=True))
        translated = dict(zip(programs, compiled, strict=True))
        objects["FORTCS"] = translated["FORTCS"]
        library = pool.submit(make_library, objects).result()
        saves = list(pool.map(link, DEMOS, [translated[d] for d in DEMOS], [library] * len(DEMOS)))
    disk = Rt11Disk.new_rx01(directory / "fortran.rx01")
    disk.put("FORTRA.SAV", compiler)
    disk.put("FORLIB.OBJ", library)
    for name, program in zip(DEMOS, saves, strict=True):
        disk.put(f"{name}.FOR", text_to_rt11(programs[name]))
        disk.put(f"{name}.SAV", program)
    disk.put("PLTX.FOR", text_to_rt11((HERE / "demos" / "PLTX.FOR").read_bytes()))
    return disk


def main() -> int:
    with tempfile.TemporaryDirectory() as name:
        disk = build(Path(name))
        (HERE / "fortran.rx01").write_bytes(disk.data)
    print(f"fortran.rx01: {disk.free_blocks()} free blocks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
