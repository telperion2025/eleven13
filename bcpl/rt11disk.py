# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
Copies files between this computer and an RT-11 disk image.

    python3 bcpl/rt11disk.py new  my.rx01                  make an empty floppy disk
    python3 bcpl/rt11disk.py dir  my.rx01
    python3 bcpl/rt11disk.py put  my.rx01 HELLO.BCP ...    this computer -> RT-11
    python3 bcpl/rt11disk.py get  my.rx01 HELLO.BCP ...    RT-11 -> this computer
    python3 bcpl/rt11disk.py del  my.rx01 HELLO.BCP ...

An image of exactly 256,256 bytes is an RX01 floppy disk, whose sectors are
interleaved. Any other image is taken as consecutive blocks, like an RK05 or
RL02. Text files get the line ends that each side expects; files of the types in
BINARY are copied unchanged. Do not change an image while an emulator has it open.
"""

from __future__ import annotations

import argparse
import struct
import sys
from pathlib import Path

BLOCK = 512
RX01_SIZE = 77 * 26 * 128
RAD50 = " ABCDEFGHIJKLMNOPQRSTUVWXYZ$.%0123456789"
BINARY = {".SAV", ".OBJ", ".SYS", ".REL", ".DAT"}
EMPTY, PERMANENT, END = 0o1000, 0o2000, 0o4000
FIRST_SEGMENT = 6                      # block of directory segment 1


class DiskError(Exception):
    """The image is not an RT-11 disk, or the request can not be met."""


def to_rad50(text: str) -> int:
    a, b, c = (RAD50.index(ch) for ch in text.upper().ljust(3)[:3])
    return (a * 40 + b) * 40 + c


def from_rad50(word: int) -> str:
    return "".join(RAD50[word // d % 40] for d in (1600, 40, 1))


def name_words(name: str) -> tuple[int, int, int]:
    stem, _, ext = name.upper().partition(".")
    allowed = set(RAD50[1:27] + RAD50[30:])
    if not 1 <= len(stem) <= 6 or len(ext) > 3 or not set(stem + ext) <= allowed:
        raise DiskError(f"{name}: an RT-11 name has 1 to 6 letters or digits, "
                        "and a type of up to 3")
    return to_rad50(stem[:3]), to_rad50(stem[3:]), to_rad50(ext)


class Rt11Disk:
    """An RT-11 disk image in memory; save() writes it back."""

    def __init__(self, path: Path, data: bytes | None = None) -> None:
        self.path = path
        self.data = bytearray(path.read_bytes() if data is None else data)
        self.rx01 = len(self.data) == RX01_SIZE
        if data is None and not 1 <= self._segment_header(1)[0] <= 31:
            raise DiskError(f"{path}: not an RT-11 disk")

    @classmethod
    def new_rx01(cls, path: Path) -> Rt11Disk:
        """An empty floppy disk, like the one that RT-11's INITIALIZE makes."""
        disk = cls(path, bytes(RX01_SIZE))
        segments, blocks = 1, 494
        start = FIRST_SEGMENT + 2 * segments
        home = bytearray(BLOCK)
        struct.pack_into("<HHH", home, 0o722, 1, FIRST_SEGMENT, to_rad50("V3A"))
        home[0o730:0o774] = b"RT11A       " + b" " * 12 + b"DECRT11A    "
        disk.write_block(1, bytes(home))
        disk._write_segment(1, [segments, 0, 1, 0, start],
                            [[EMPTY, 0, 0, 0, blocks - start, 0, 0]])
        return disk

    def save(self) -> None:
        self.path.write_bytes(self.data)

    # --- blocks ----------------------------------------------------------

    def _pieces(self, block: int) -> list[slice]:
        """The parts of the image that hold a block."""
        if not self.rx01:
            return [slice(block * BLOCK, (block + 1) * BLOCK)]
        pieces = []
        for n in range(4 * block, 4 * block + 4):
            track, i = divmod(n, 26)
            sector = (2 * i + (i >= 13) + 6 * track) % 26
            at = ((track + 1) * 26 + sector) * 128    # RT-11 does not use track 0
            pieces.append(slice(at, at + 128))
        return pieces

    def read_block(self, block: int) -> bytes:
        return b"".join(self.data[p] for p in self._pieces(block)).ljust(BLOCK, b"\0")

    def write_block(self, block: int, content: bytes) -> None:
        content = content.ljust(BLOCK, b"\0")
        pieces = self._pieces(block)
        if not self.rx01 and len(self.data) < pieces[0].stop:
            self.data.extend(bytes(pieces[0].stop - len(self.data)))
        for i, piece in enumerate(pieces):
            size = piece.stop - piece.start
            self.data[piece] = content[i * size:(i + 1) * size]

    # --- directory -------------------------------------------------------

    def _segment(self, number: int) -> bytes:
        block = FIRST_SEGMENT + 2 * (number - 1)
        return self.read_block(block) + self.read_block(block + 1)

    def _segment_header(self, number: int) -> list[int]:
        return list(struct.unpack_from("<5H", self._segment(number)))

    def _write_segment(self, number: int, header: list[int], entries: list[list[int]]) -> None:
        extra = header[3] // 2
        words = header + [w for e in entries for w in e] + [END]
        if len(words) > 512 - (7 + extra):
            raise DiskError(f"{self.path}: directory is full")
        raw = struct.pack(f"<{len(words)}H", *words).ljust(2 * BLOCK, b"\0")
        block = FIRST_SEGMENT + 2 * (number - 1)
        self.write_block(block, raw[:BLOCK])
        self.write_block(block + 1, raw[BLOCK:])

    def _segments(self) -> list[tuple[int, list[int], list[list[int]]]]:
        """(number, header, entries) of every directory segment in use."""
        result, number = [], 1
        while number and len(result) < 31:
            raw = self._segment(number)
            header = list(struct.unpack_from("<5H", raw))
            size, at, entries = 14 + header[3], 10, []
            while at + size <= len(raw):
                entry = list(struct.unpack_from(f"<{size // 2}H", raw, at))
                if entry[0] & END:
                    break
                entries.append(entry)
                at += size
            result.append((number, header, entries))
            number = header[1]
        return result

    def files(self) -> dict[str, tuple[int, int]]:
        """name -> (first block, length in blocks)"""
        found = {}
        for _, header, entries in self._segments():
            block = header[4]
            for e in entries:
                if e[0] & PERMANENT:
                    name = (from_rad50(e[1]) + from_rad50(e[2])).rstrip()
                    found[f"{name}.{from_rad50(e[3]).rstrip()}"] = (block, e[4])
                block += e[4]
        return found

    def free_blocks(self) -> int:
        return sum(e[4] for _, _, entries in self._segments()
                   for e in entries if not e[0] & PERMANENT)

    # --- files -----------------------------------------------------------

    def get(self, name: str) -> bytes:
        name = name.upper() if "." in name else name.upper() + "."
        if name not in self.files():
            raise DiskError(f"{name}: not on {self.path}")
        start, length = self.files()[name]
        return b"".join(self.read_block(b) for b in range(start, start + length))

    def delete(self, name: str) -> bool:
        words = list(name_words(name))
        for number, header, entries in self._segments():
            for i, e in enumerate(entries):
                if e[0] & PERMANENT and e[1:4] == words:
                    entries[i][0] = EMPTY
                    i = 0
                    while i + 1 < len(entries):        # join neighbouring empty areas
                        if not (entries[i][0] | entries[i + 1][0]) & PERMANENT:
                            entries[i][4] += entries.pop(i + 1)[4]
                        else:
                            i += 1
                    self._write_segment(number, header, entries)
                    return True
        return False

    def put(self, name: str, content: bytes) -> None:
        words = list(name_words(name))
        length = max(1, -(-len(content) // BLOCK))
        self.delete(name)
        for number, header, entries in self._segments():
            block = header[4]
            for i, e in enumerate(entries):
                if not e[0] & PERMANENT and e[4] >= length:
                    new = [PERMANENT, *words, length, 0, 0] + [0] * (header[3] // 2)
                    rest = [EMPTY, 0, 0, 0, e[4] - length, 0, 0] + [0] * (header[3] // 2)
                    entries[i:i + 1] = [new, rest] if rest[4] else [new]
                    self._write_segment(number, header, entries)
                    for n in range(length):
                        self.write_block(block + n, content[n * BLOCK:(n + 1) * BLOCK])
                    return
                block += e[4]
        raise DiskError(f"{name}: no room for {length} blocks on {self.path}")


def is_binary(name: str) -> bool:
    return Path(name).suffix.upper() in BINARY


def text_to_rt11(content: bytes) -> bytes:
    return content.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")


def text_from_rt11(content: bytes) -> bytes:
    return content.replace(b"\0", b"").replace(b"\r\n", b"\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0].strip())
    parser.add_argument("command", choices=["new", "dir", "put", "get", "del"])
    parser.add_argument("image", type=Path)
    parser.add_argument("files", nargs="*", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "new":
            if args.image.exists():
                raise DiskError(f"{args.image} exists already")
            Rt11Disk.new_rx01(args.image).save()
            return 0
        disk = Rt11Disk(args.image)
        for path in args.files:
            name = path.name.upper()
            if args.command == "put":
                content = path.read_bytes()
                disk.put(name, content if is_binary(name) else text_to_rt11(content))
            elif args.command == "get":
                content = disk.get(name)
                path.write_bytes(content if is_binary(name) else text_from_rt11(content))
            elif args.command == "del" and not disk.delete(name):
                raise DiskError(f"{name}: not on {disk.path}")
        if args.command in ("put", "del"):
            disk.save()
        if args.command == "dir":
            for name, (_, length) in disk.files().items():
                print(f"{name:<10} {length:5}")
            print(f"{disk.free_blocks()} free blocks")
    except (DiskError, OSError) as error:
        print(f"rt11disk: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
