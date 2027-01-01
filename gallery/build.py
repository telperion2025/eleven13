# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
Makes gallery.rx01, the RT-11 floppy disk with the gallery, from its source.

    uv run python gallery/build.py                  a second or two
    uv run python gallery/build.py --pictures DIR   also run it on the emulated 11/03
                                                    and save SVG pictures

The BCPL compiler and its run time system come from bcpl/.
"""

from __future__ import annotations

import argparse
import importlib.util
import shutil
import sys
import tempfile
from pathlib import Path
from types import ModuleType

HERE = Path(__file__).resolve().parent
BCPL = HERE.parent / "bcpl"
sys.path[:0] = [str(BCPL), str(HERE.parent)]

from bootstrap import run  # noqa: E402
from rt11disk import Rt11Disk, text_to_rt11  # noqa: E402

from pdp11.graphics.tek4010 import Mark, Tek4010, hard_copy  # noqa: E402

SOURCES = ["ART.BCP", "GRAVEL.BCP", "SQUARE.BCP", "CUBES.BCP"]
PIECES = {"gravel": "1 1968", "squares": "2 1974", "cubes": "3 1975"}


def build(directory: Path) -> Rt11Disk:
    """Make everything in directory. The disk is not saved yet."""
    for path in [*(HERE / name for name in SOURCES), BCPL / "LIBHDR.BCP", BCPL / "TEK.BCP",
                 BCPL / "BCPL.BCP", BCPL / "BCPLB.BCP", BCPL / "BLIB.BCP"]:
        shutil.copyfile(path, directory / path.name)
    system = Rt11Disk(BCPL / "bcpl.rx01").get("BCPLRT.SAV")
    (directory / "BCPLRT.SAV").write_bytes(system)
    code, messages = run(directory, ["BCPL.BCP"], ["ART"])
    if code:
        raise RuntimeError(messages)
    disk = Rt11Disk.new_rx01(directory / "gallery.rx01")
    disk.put("ART.SAV", (directory / "ART.SAV").read_bytes())
    for name in SOURCES:
        disk.put(name, text_to_rt11((HERE / name).read_bytes()))
    return disk


def bcpl_build() -> ModuleType:
    """bcpl/build.py, which has the same name as this file"""
    spec = importlib.util.spec_from_file_location("bcpl_build", BCPL / "build.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PROMPT = "Picture? "


def draw(directory: Path, floppy: Path, requests: list[str]) -> list[list[Mark]]:
    """Run the gallery on an 11/03 whose console is a 4010. The result is what is on
    the tube just before it asks for the next picture."""
    rt11 = bcpl_build().Rt11(directory, [floppy])
    rt11.command("RUN DX0:ART", until=PROMPT)
    pictures = []
    for request in requests:
        start = len(rt11.backend.output)
        rt11.command(request, until=PROMPT, millions=60)
        tube = Tek4010(lambda _: None)
        shown = bytes(b & 0o177 for b in rt11.backend.output[start:])
        for byte in shown[:shown.rindex(PROMPT.encode())]:
            tube.feed(byte)
        pictures.append(list(tube.stored))
    rt11.command("Q")
    return pictures


def main() -> int:
    parser = argparse.ArgumentParser(description="Make gallery.rx01 from the BCPL sources.")
    parser.add_argument("--pictures", type=Path, metavar="DIR",
                        help="let the emulated 11/03 draw one of each, and save them there")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as name:
        disk = build(Path(name))
        (HERE / "gallery.rx01").write_bytes(disk.data)
        if args.pictures:
            disk.save()
            drawn = draw(Path(name), disk.path, list(PIECES.values()))
            for piece, marks in zip(PIECES, drawn, strict=True):
                (args.pictures / f"{piece}.svg").write_text(hard_copy(marks))
    print(f"gallery.rx01: {disk.free_blocks()} free blocks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
