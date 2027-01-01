# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""Tests of the computer art gallery in gallery/, a BCPL program for the Tektronix 4010."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

from pdp11.graphics.tek4010 import HEIGHT, WIDTH, Character, Vector

GALLERY = Path(__file__).parents[2] / "gallery"


@pytest.fixture(scope="module")
def gallery() -> ModuleType:
    spec = importlib.util.spec_from_file_location("gallery_build", GALLERY / "build.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_floppy_is_up_to_date(gallery: ModuleType, tmp_path: Path) -> None:
    """After a change to a source, or to the compiler, run gallery/build.py."""
    assert gallery.build(tmp_path).data == (GALLERY / "gallery.rx01").read_bytes()


@pytest.mark.slow
@pytest.mark.parametrize("piece, name, lines", [
    ("1", "GRAVEL, AFTER GEORG NEES", 20 * 16 * 4),
    ("2", "SQUARES, AFTER VERA MOLNAR", None),
    ("3", "CUBES, AFTER MANFRED MOHR", None),
])
def test_pictures(gallery: ModuleType, tmp_path: Path, piece: str, name: str,
                  lines: int | None) -> None:
    disk = gallery.build(tmp_path)
    disk.save()
    # A number, the same one again (its last four digits count), and a new picture
    first, again, new = gallery.draw(tmp_path, disk.path,
                                     [f"{piece} 1968", f"{piece} 71968", ""])
    assert first == again
    vectors = [m for m in first if isinstance(m, Vector)]
    assert vectors != [m for m in new if isinstance(m, Vector)]
    if lines:
        assert len(vectors) == lines
    for v in vectors:
        assert 0 <= min(v.x0, v.x1) and max(v.x0, v.x1) < WIDTH
        assert 30 < min(v.y0, v.y1) and max(v.y0, v.y1) < HEIGHT - 40
    caption = "".join(chr(m.code) for m in first if isinstance(m, Character))
    assert caption == f"{name}. NO. 1968".replace(" ", "")
