"""
Instruction-by-instruction comparison with SIMH, the reference PDP-11 simulator.

Generates random single-instruction cases, runs each one on SIMH's 11/70 and on
eleven13's 11/70, and compares R0-R5, SP, PC, the condition codes and the memory
the instruction could have touched. The seed is fixed, so a failure repeats.

Skipped when SIMH is not installed (`apt install simh` provides the `pdp11`
command; CI installs it).

Not covered: FP11, FIS, CIS and the MMU. Cases that touch the I/O page are
dropped because the two emulators have different devices attached.
"""

from __future__ import annotations

import random
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from pdp11.board import SystemBoard
from pdp11.config.profiles import PROFILES
from pdp11.cpu.registers import PSW, Reg
from pdp11.system_clock import SystemClock

SIMH = shutil.which("pdp11")
pytestmark = pytest.mark.skipif(SIMH is None, reason="SIMH (`pdp11`) is not installed")

CASES_PER_GROUP = 60
SEED = 11
CODE = 0o1000                       # the instruction under test
DATA, DATA_END = 0o2000, 0o2200     # randomised, then compared
HANDLERS, HANDLERS_END = 0o400, 0o700
VECTORS = (0o4, 0o10, 0o14, 0o20, 0o24, 0o30, 0o34, 0o240, 0o244, 0o250)
BR_SELF = 0o777
IPL7 = 0o340
REGISTER_NAMES = ("R0", "R1", "R2", "R3", "R4", "R5", "SP", "PC")

# How a group's operand fields are filled in.
TWO, ONE, JUMP, NONE, RETURN = "two operands", "one operand", "jump", "none", "return"

_rng = random.Random(SEED)
_pick = _rng.choice
_below = _rng.randrange

_BRANCHES = [n << 8 for n in (1, 2, 3, 4, 5, 6, 7)] + [n << 8 for n in range(0o200, 0o210)]


def _groups() -> dict[str, tuple[str, Callable[[], int]]]:
    """Group name -> (operand style, generator of the opcode's fixed bits)."""
    groups: dict[str, tuple[str, Callable[[], int]]] = {}
    for name, op in {"MOV": 1, "CMP": 2, "BIT": 3, "BIC": 4, "BIS": 5}.items():
        groups[name] = (TWO, lambda op=op: op << 12)
        groups[name + "B"] = (TWO, lambda op=op: 0o100000 | op << 12)
    groups["ADD"] = (TWO, lambda: 0o060000)
    groups["SUB"] = (TWO, lambda: 0o160000)
    singles = ("CLR", "COM", "INC", "DEC", "NEG", "ADC", "SBC", "TST", "ROR", "ROL", "ASR", "ASL")
    for i, name in enumerate(singles):
        groups[name] = (ONE, lambda i=i: (0o50 + i) << 6)
        groups[name + "B"] = (ONE, lambda i=i: 0o100000 | (0o50 + i) << 6)
    groups["SWAB"] = (ONE, lambda: 0o000300)
    groups["SXT"] = (ONE, lambda: 0o006700)
    for name, op in {"MUL": 0, "DIV": 1, "ASH": 2, "ASHC": 3, "XOR": 4}.items():
        groups[name] = (ONE, lambda op=op: 0o070000 | op << 9 | _below(6) << 6)
    groups["MFPI/MTPI/MFPD/MTPD"] = (ONE, lambda: _pick([0o6500, 0o6600, 0o106500, 0o106600]))
    groups["JMP"] = (JUMP, lambda: 0o000100)
    groups["JSR"] = (JUMP, lambda: 0o004000 | _pick([0, 1, 2, 3, 4, 5, 7]) << 6)
    groups["RTS"] = (RETURN, lambda: 0o000200 | _pick([0, 1, 2, 3, 4, 5, 7]))
    groups["MARK"] = (RETURN, lambda: 0o006400 | _below(8))
    groups["RTI/RTT"] = (RETURN, lambda: _pick([0o2, 0o6]))
    groups["SOB"] = (NONE, lambda: 0o077000 | _below(6) << 6 | _below(1, 0o40))
    groups["branches"] = (NONE, lambda: _pick(_BRANCHES) | _below(256))
    groups["condition codes"] = (NONE, lambda: 0o240 | _below(32))
    groups["EMT/TRAP/BPT/IOT"] = (NONE, lambda: _pick([0o104000 | _below(512), 0o3, 0o4]))
    groups["SPL"] = (NONE, lambda: 0o000230 | _below(8))
    return groups


GROUPS = _groups()
CHANGES_PC = {"JMP", "JSR", "RTS", "MARK", "RTI/RTT", "SOB", "branches"}


@dataclass
class Case:
    group: str
    code: list[int]                 # opcode and its index/immediate words, padded with NOPs
    regs: list[int]                 # R0-R5, SP
    psw: int
    data: list[int]


@dataclass
class Result:
    regs: list[int]                 # R0-R5, SP, PC
    flags: int
    data: list[int]


def _pointer() -> int:
    """An even address well inside the data area."""
    return _below(0o2050, 0o2130) & ~1


def _value() -> int:
    return _pick([_below(65536), _below(65536), 0, 1, 0o77777, 0o100000, 0o177777])


def _make_case(group: str) -> Case:
    style, opcode = GROUPS[group]
    op = opcode()
    regs = [_value() for _ in range(6)] + [_pointer()]
    data = [_pointer() if i % 2 == 0 else _value() for i in range((DATA_END - DATA) // 2)]
    extra: list[int] = []

    def operand(first_mode: int = 0) -> int:
        """A random mode/register field, with registers and index words set up
        so that the operand lands in the data area."""
        mode, reg = _below(first_mode, 8), _below(6)
        if first_mode == 0 and _below(8) == 0:
            reg = _pick([6, 7])
        if reg == 7 and mode not in (2, 6):
            mode = 6                                # don't let operands modify the code
        if mode and reg < 6:
            regs[reg] = _pointer()
        if mode >= 6:
            pc = CODE + 2 * len(extra) + 4
            extra.append((_pointer() - pc if reg == 7 else 2 * _below(-8, 8)) & 0o177777)
        elif reg == 7:
            extra.append(_below(65536))
        return mode << 3 | reg

    if style == TWO:
        op |= operand() << 6
        op |= operand()
    elif style == ONE:
        op |= operand()
    elif style == JUMP:
        op |= operand(first_mode=1)
    elif style == RETURN:
        regs[:6] = [_pointer() for _ in range(6)]
        if group == "RTI/RTT":
            top = (regs[6] - DATA) // 2
            data[top], data[top + 1] = _pointer(), IPL7 | _below(16)
    code = ([op, *extra] + [0o240] * 4)[:4]
    return Case(group, code, regs, IPL7 | _below(16), data)


def _run_simh(cases: list[Case], script: Path) -> list[Result]:
    assert SIMH is not None
    examine = f"ex r0,r1,r2,r3,r4,r5,sp,pc,psw\nex {DATA:o}-{DATA_END - 2:o}\n"
    lines = ["set cpu 11/70", "set cpu 256k", "set cpu nocis",
             f"dep {HANDLERS:o}-{HANDLERS_END - 2:o} {BR_SELF:o}"]
    for vector in VECTORS:
        lines += [f"dep {vector:o} {HANDLERS + vector:o}", f"dep {vector + 2:o} {IPL7:o}"]
    for case in cases:
        lines.append("reset cpu")
        lines += [f"dep {CODE + 2 * i:o} {w:o}" for i, w in enumerate(case.code)]
        lines += [f"dep {DATA + 2 * i:o} {w:o}" for i, w in enumerate(case.data)]
        lines.append(f"dep psw {case.psw:o}")
        lines += [f"dep {name} {w:o}" for name, w in zip(REGISTER_NAMES, case.regs, strict=False)]
        lines += [f"dep pc {CODE:o}", "step 1", "echo CASE", examine]
        # SIMH takes a trap at the start of the NEXT step, eleven13 at the end of this one
        lines += [] if case.group in CHANGES_PC else ["step 1"]
        lines += ["echo AGAIN", examine]
    script.write_text("\n".join([*lines, "quit", ""]))
    out = subprocess.run([SIMH, str(script)], capture_output=True, text=True,
                         stdin=subprocess.DEVNULL, timeout=120, check=False).stdout

    def parse(text: str) -> Result:
        values = {k: int(v, 8) for k, v in re.findall(r"^(\w+):\s+([0-7]+)", text, re.M)}
        return Result([values[name] for name in REGISTER_NAMES], values["PSW"] & 0o17,
                      [values[f"{a:o}"] for a in range(DATA, DATA_END, 2)])

    results = []
    for case, block in zip(cases, out.split("CASE")[1:], strict=True):
        first, second = (parse(part) for part in block.split("AGAIN"))
        trapped = case.group not in CHANGES_PC and HANDLERS <= second.regs[7] < HANDLERS_END
        results.append(second if trapped else first)
    return results


def _run_eleven13(cases: list[Case], monkeypatch: pytest.MonkeyPatch) -> list[Result | None]:
    """One result per case; None when the case touched the I/O page."""
    board = SystemBoard(PROFILES["11/70"], SystemClock(), ram_words=0o100000)
    ram, state = board.ram, board.cpu.state
    io_accesses: list[int] = []
    resolve = board.io_page._resolve

    def recording_resolve(addr: int):
        io_accesses.append(addr)
        return resolve(addr)

    monkeypatch.setattr(board.io_page, "_resolve", recording_resolve)
    for addr in range(HANDLERS, HANDLERS_END, 2):
        ram.write_word(addr, BR_SELF)
    results: list[Result | None] = []
    for case in cases:
        for vector in VECTORS:
            ram.write_word(vector, HANDLERS + vector)
            ram.write_word(vector + 2, IPL7)
        for i, w in enumerate(case.code):
            ram.write_word(CODE + 2 * i, w)
        for i, w in enumerate(case.data):
            ram.write_word(DATA + 2 * i, w)
        state.psw.value = case.psw
        state.halted = state.waiting = False
        for i, w in enumerate(case.regs):
            state.R[i] = w
        state.R[Reg.PC] = CODE
        io_accesses.clear()
        board.cpu.step()
        flags = state.psw.value & (PSW.N | PSW.Z | PSW.V | PSW.C)
        data = [ram.read_word(a) for a in range(DATA, DATA_END, 2)]
        results.append(None if io_accesses else Result(list(state.R[:8]), flags, data))
    return results


def _ignore_flags_of_aborted_instruction(result: Result) -> None:
    """After a bus error (trap to 4) the pushed condition codes depend on how far
    the instruction got, which DEC leaves undefined. Clear them."""
    if result.regs[7] == HANDLERS + 0o4:
        saved_psw = (result.regs[6] + 2 - DATA) // 2
        result.data[saved_psw] &= ~0o17


def _describe(case: Case, ours: Result, simh: Result) -> str:
    def octal(words: list[int]) -> str:
        return " ".join(f"{w:06o}" for w in words)

    changed = [f"{DATA + 2 * i:o}: eleven13 {a:06o}, SIMH {b:06o}"
               for i, (a, b) in enumerate(zip(ours.data, simh.data, strict=True)) if a != b]
    return (f"\n{case.group}: code {octal(case.code)}, NZVC {case.psw & 0o17:04b}"
            f"\n  before   {octal(case.regs)}"
            f"\n  eleven13 {octal(ours.regs)} NZVC {ours.flags:04b}"
            f"\n  SIMH     {octal(simh.regs)} NZVC {simh.flags:04b}"
            + "".join(f"\n  {line}" for line in changed))


def test_instructions_match_simh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _rng.seed(SEED)
    cases = [_make_case(group) for group in GROUPS for _ in range(CASES_PER_GROUP)]
    simh = _run_simh(cases, tmp_path / "cases.sim")
    ours = _run_eleven13(cases, monkeypatch)
    compared = dict.fromkeys(GROUPS, 0)
    failures = []
    for case, mine, reference in zip(cases, ours, simh, strict=True):
        if mine is None:
            continue
        compared[case.group] += 1
        _ignore_flags_of_aborted_instruction(mine)
        _ignore_flags_of_aborted_instruction(reference)
        if mine != reference:
            failures.append(_describe(case, mine, reference))
    assert min(compared.values()) > CASES_PER_GROUP // 2, compared   # the test still tests
    assert not failures, f"{len(failures)} mismatches, first 10:" + "".join(failures[:10])
