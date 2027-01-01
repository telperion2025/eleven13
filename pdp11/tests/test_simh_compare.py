# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
Instruction-by-instruction comparison with SIMH, the reference PDP-11 simulator.

Generates random single-instruction cases for each machine, runs every one on
SIMH and on eleven13, and compares the registers, the PSW and the memory the
instruction could have touched, plus the floating-point and memory management
registers for the groups that use them. The seed is fixed, so a failure repeats.

Skipped when SIMH is not installed (`apt install simh` provides the `pdp11`
command; CI installs it).

Not covered: CIS, and the T bit. Cases that stray outside the memory set up here
are dropped: the I/O page because the two emulators have different devices
attached, other memory because earlier cases have written to it.
"""

from __future__ import annotations

import random
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from pdp11.board import SystemBoard
from pdp11.config.profiles import PROFILES, CpuCap
from pdp11.cpu.mmu import (
    MD_KER,
    MD_SUP,
    MD_USR,
    PDR_A,
    PDR_ACF,
    PDR_W,
    SPACE_D,
    SPACE_I,
    apr_index,
)
from pdp11.cpu.registers import Reg
from pdp11.cpu.trap_requests import CPUERR_RED, TRAP_RED
from pdp11.system_clock import SystemClock

SIMH = shutil.which("pdp11")
pytestmark = pytest.mark.skipif(SIMH is None, reason="SIMH (`pdp11`) is not installed")

CASES_PER_GROUP = 60
SEED = 11
CODE, CODE_END = 0o1000, 0o1030     # the instruction under test
DATA, DATA_END = 0o2000, 0o2400     # randomised, then compared
HANDLERS, HANDLERS_END = 0o400, 0o700
VECTORS = (0o4, 0o10, 0o14, 0o20, 0o24, 0o30, 0o34, 0o240, 0o244, 0o250)
ABORT_VECTORS = (0o4, 0o250)
BR_SELF = 0o777
IPL7 = 0o340
CONDITION_CODES = 0o17

# SIMH's commands for each machine: 256 KB (56 KB without an MMU), same options.
SIMH_SETUP = {
    "11/03": ["set cpu 11/03", "set cpu eis", "set cpu fis", "set cpu 32k"],
    "11/20": ["set cpu 11/20", "set cpu 32k"],
    "11/70": ["set cpu 11/70", "set cpu 256k"],
    "11/94": ["set cpu 11/94", "set cpu 256k"],
}
RAM_WORDS = {"11/03": 0o40000, "11/20": 0o40000, "11/70": 0o400000, "11/94": 0o400000}

# How a group's operand fields are filled in.
TWO, ONE, JUMP, NONE, RETURN = "two operands", "one operand", "jump", "none", "return"
FLOAT, FIS, MAPPED = "floating point", "FIS", "MMU on"

_rng = random.Random(SEED)
_pick = _rng.choice
_below = _rng.randrange

_BRANCHES = [n << 8 for n in (1, 2, 3, 4, 5, 6, 7)] + [n << 8 for n in range(0o200, 0o210)]
Groups = dict[str, tuple[str, Callable[[], int]]]


def _groups() -> Groups:
    """Group name -> (operand style, generator of the opcode's fixed bits)."""
    groups: Groups = {}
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
    groups["MTPS/MFPS"] = (ONE, lambda: _pick([0o106400, 0o106700]))
    groups["JMP"] = (JUMP, lambda: 0o000100)
    groups["JSR"] = (JUMP, lambda: 0o004000 | _pick([0, 1, 2, 3, 4, 5, 7]) << 6)
    groups["RTS"] = (RETURN, lambda: 0o000200 | _pick([0, 1, 2, 3, 4, 5, 7]))
    groups["MARK"] = (RETURN, lambda: 0o006400 | _below(8))
    groups["RTI/RTT"] = (RETURN, lambda: _pick([0o2, 0o6]))
    groups["SOB"] = (NONE, lambda: 0o077000 | _below(6) << 6 | _below(1, 0o40))
    groups["branches"] = (NONE, lambda: _pick(_BRANCHES) | _below(256))
    groups["condition codes"] = (NONE, lambda: 0o240 | _below(32))
    groups["EMT/TRAP/BPT/IOT"] = (NONE, lambda: _pick([0o104000 | _below(512), 0o3, 0o4]))
    groups["SPL/MFPT/reserved"] = (NONE, lambda: _pick([0o230 | _below(8), 0o7, 0o10, 0o210]))
    return groups


_FP_NAMES = ("specials", "CLRf-NEGf", "MULf", "MODf", "ADDf", "LDf", "SUBf", "CMPf",
             "STf", "DIVf", "STEXP", "STCfi", "STCff", "LDEXP", "LDCif", "LDCff")

INTEGER_GROUPS = _groups()
FP_GROUPS: Groups = {
    "FP11 " + name: (FLOAT, lambda i=i: 0o170000 | i << 8 | _below(4) << 6)
    for i, name in enumerate(_FP_NAMES)}
FIS_GROUPS: Groups = {"FIS": (FIS, lambda: 0o075000 | _pick([0, 0o10, 0o20, 0o30]) | _below(6))}
_UNMAPPED = {"SPL/MFPT/reserved"}
# The same instructions with memory management on, in random modes.
MMU_GROUPS: Groups = {
    "MMU " + name: (MAPPED, generate)
    for name, (_, generate) in {**INTEGER_GROUPS, **FP_GROUPS}.items() if name not in _UNMAPPED}


@dataclass
class Case:
    group: str
    code: list[int]                 # opcode and its index/immediate words, padded with NOPs
    data: list[int]
    registers: dict[str, int]       # SIMH register name -> value
    vector_psw: int = IPL7          # for traps that software asks for
    compared: list[str] = field(default_factory=list)

    def handler_psw(self, vector: int) -> int:
        return IPL7 if vector in ABORT_VECTORS else self.vector_psw


@dataclass
class Result:
    registers: dict[str, int]
    data: list[int]


# -- random cases -------------------------------------------------------------------

BASE_REGISTERS = ["R00", "R01", "R02", "R03", "R04", "R05", "KSP", "PSW"]
FP_REGISTERS = ["FPS", "FEC", "FEA"] + [f"FAC{i}{half}" for i in range(6) for half in "HL"]
_MODES = {"K": MD_KER, "S": MD_SUP, "U": MD_USR}
_SPACES = {"I": SPACE_I, "D": SPACE_D}
# Pages 0 and 1 of every mode and space are set up and compared.
_PAGES = {f"{m}{s}P%sR{page}": apr_index(_SPACES[s], _MODES[m], page)
          for m in _MODES for s in _SPACES for page in (0, 1)}
PARS = {name % "A": index for name, index in _PAGES.items()}
PDRS = {name % "D": index for name, index in _PAGES.items()}
MMU_REGISTERS = ["R10", "R11", "R12", "R13", "R14", "R15", "SSP", "USP",
                 "MMR0", "MMR1", "MMR2", "MMR3", "CPUERR", *PDRS]


def _value() -> int:
    return _pick([_below(65536), _below(65536), 0, 1, 0o77777, 0o100000, 0o177777])


def _float() -> int:
    """A D-format number, biased towards the awkward ones."""
    exponent = _pick([0, 1, 2, 0o177, 0o200, 0o201, 0o220, 0o230, 0o240, 0o270, 0o376, 0o377,
                      _below(0o170, 0o250), _below(256)])
    fraction = _pick([0, (1 << 55) - 1, 0o77777777 << 32, 1 << 31, 0o37777777777,
                      _below(1 << 55), _below(1 << 23) << 32])
    return _below(2) << 63 | exponent << 55 | fraction


def _make_case(group: str, style: str, opcode: Callable[[], int]) -> Case:
    op = opcode()
    page = _pick([0, 0, 0o20000]) if style == MAPPED else 0

    def pointer() -> int:
        """An even address well inside the data area."""
        return page | _below(0o2050, 0o2130) & ~1

    regs = [_value() for _ in range(6)] + [pointer()]
    data = [pointer() if i % 2 == 0 else _value() for i in range((DATA_END - DATA) // 2)]
    extra: list[int] = []

    def operand(first_mode: int = 0, last_register: int = 7) -> int:
        """A random mode/register field, with registers and index words set up
        so that the operand lands in the data area."""
        mode, reg = _below(first_mode, 8), _below(6)
        if first_mode == 0 and _below(8) == 0:
            reg = _pick([6, 7])
        if reg == 7 and mode not in (2, 6):
            mode = 6                                # don't let operands modify the code
        if mode and reg < 6:
            regs[reg] = pointer()
        if mode >= 6:
            pc = CODE + 2 * len(extra) + 4
            extra.append((pointer() - pc if reg == 7 else 2 * _below(-8, 8)) & 0o177777)
        elif reg == 7:
            extra.append(_below(65536))
        return mode << 3 | reg

    def put_floats() -> None:
        for i in range(0, len(data) - 3, 4):
            if _below(3):
                number = _float()
                data[i:i + 4] = [number >> shift & 0o177777 for shift in (48, 32, 16, 0)]

    registers: dict[str, int] = {}
    fields = style
    name = group.removeprefix("MMU ")
    if style == MAPPED:
        fields = {**INTEGER_GROUPS, **FP_GROUPS}[name][0]
    if fields == TWO:
        op |= operand() << 6
        op |= operand()
    elif fields == ONE:
        op |= operand()
    elif fields == JUMP:
        op |= operand(first_mode=1)
    elif fields == RETURN:
        regs[:6] = [pointer() for _ in range(6)]
        if name == "RTI/RTT":
            top = (regs[6] - page - DATA) // 2
            modes = _pick([0, 0o140000, 0o040000, 0o170000, 0o144000]) if style == MAPPED else 0
            data[top], data[top + 1] = pointer(), modes | IPL7 | _below(16)
    elif fields == FIS:
        put_floats()
        regs[op & 7] = pointer()
        # SIMH 3.8.1 takes a negative accumulator for zero (it tests the wrong
        # half of the number), so only positive ones can be compared.
        data[(regs[op & 7] + 4 - DATA) // 2] &= 0o77777
    elif fields == FLOAT:
        put_floats()
        if op == 0o170000:                          # CFCC, SETF, SETI, SETD, SETL, illegal
            op |= _pick([0, 1, 2, 0o11, 0o12, 3, 0o77])
        else:
            op |= operand()
        registers["FPS"] = _below(1 << 16) & 0o147757 & _pick([0o177777, 0o137777, 0o040357])
        registers["FEC"] = registers["FEA"] = 0
        for i in range(6):
            number = _float()
            registers[f"FAC{i}H"], registers[f"FAC{i}L"] = number >> 32, number & 0xFFFFFFFF
    registers |= {f"R0{i}": value for i, value in enumerate(regs[:6])}
    registers["KSP"] = regs[6]
    registers["PSW"] = IPL7 | _below(16)
    compared = BASE_REGISTERS + (FP_REGISTERS if fields == FLOAT else [])
    code = ([op, *extra] + [0o240] * 12)[:12]        # MARK reads up to 10 words on
    case = Case(group, code, data, registers, compared=compared)
    if style == MAPPED:
        _add_mapping(case, pointer)
    return case


def _add_mapping(case: Case, pointer: Callable[[], int]) -> None:
    """Turn memory management on, in random modes and with random page
    protection. Page 0 of every I space and of kernel D space stays usable, so
    that both emulators can fetch the instruction and reach the trap handler."""
    registers = case.registers
    modes = [MD_KER, MD_SUP, MD_USR]
    registers["PSW"] |= _pick(modes) << 14 | _pick(modes) << 12 | _pick([0, 0o4000])
    registers |= {f"R1{i}": _value() for i in range(6)}
    registers["SSP"], registers["USP"] = pointer(), pointer()
    registers["MMR0"] = 1 | _pick([0, 0o1000]) | _pick([0, 0, 0, 0, 0o100000])
    registers["MMR3"] = _below(8) | _pick([0, 0o20])
    registers["MMR1"] = registers["MMR2"] = 0
    registers["CPUERR"] = 0
    for name in PARS:
        registers[name] = _pick([0, 0, 1, 2])
    for name in PDRS:
        access = _pick([6, 6, 6, 6, 0, 1, 2, 3, 4, 5, 7])
        if name[0] == "K" and access in (4, 5) and registers["MMR0"] & 0o1000:
            access = 6      # a kernel stack that traps on every push never stops trapping
        length = _pick([0o177, 0o177, 0o177, 0o17, 0o20, 0o21, 0])
        registers[name] = length << 8 | _pick([0, 0, 0, 0o10]) | access
    for name in ("KIP%sR0", "SIP%sR0", "UIP%sR0", "KDP%sR0"):
        registers[name % "A"] = 0
        registers[name % "D"] = 0o77400 | _pick([6, 6, 6, 5, 2] if name[0] != "K" else [6])
    # Handlers for aborts run in kernel mode: if they could not push onto their
    # stack they would trap for ever.
    case.vector_psw = IPL7 | _pick([0, 0, 0, 0o040000, 0o140000]) | _pick([0, 0o4000])
    case.compared = case.compared + MMU_REGISTERS


# -- running them ---------------------------------------------------------------------

def _run_simh(machine: str, cases: list[Case], script: Path) -> list[tuple[Result, Result]]:
    """For each case, the state after one step and after two. SIMH takes a trap
    at the start of the next step."""
    assert SIMH is not None
    lines = [*SIMH_SETUP[machine], "dep stop_spa 0"]
    for case in cases:
        examine = f"ex pc,{','.join(case.compared)}\nex {DATA:o}-{DATA_END - 2:o}\n"
        lines += ["reset cpu", f"dep 0-{HANDLERS - 2:o} 0",
                  f"dep {HANDLERS:o}-{HANDLERS_END - 2:o} {BR_SELF:o}"]
        for vector in VECTORS:
            lines += [f"dep {vector:o} {HANDLERS + vector:o}",
                      f"dep {vector + 2:o} {case.handler_psw(vector):o}"]
        lines += [f"dep {CODE + 2 * i:o} {w:o}" for i, w in enumerate(case.code)]
        lines += [f"dep {DATA + 2 * i:o} {w:o}" for i, w in enumerate(case.data)]
        lines += [f"dep {name} {value:o}" for name, value in case.registers.items()]
        lines += [f"dep pc {CODE:o}", "step 1", "echo CASE", examine,
                  "step 1", "echo AGAIN", examine]
    script.write_text("\n".join([*lines, "quit", ""]))
    out = subprocess.run([SIMH, str(script)], capture_output=True, text=True,
                         stdin=subprocess.DEVNULL, timeout=300, check=False).stdout

    def parse(case: Case, text: str) -> Result:
        values = {k: int(v, 8) for k, v in re.findall(r"^(\w+):\s+([0-7]+)", text, re.M)}
        return Result({name: values[name] for name in ["PC", *case.compared]},
                      [values[f"{a:o}"] for a in range(DATA, DATA_END, 2)])

    results = []
    for case, block in zip(cases, out.split("CASE")[1:], strict=True):
        first, second = (parse(case, part) for part in block.split("AGAIN"))
        results.append((first, second))
    return results


class Eleven13:
    """eleven13 with registers accessible under SIMH's names."""

    def __init__(self, machine: str) -> None:
        self.board = SystemBoard(PROFILES[machine], SystemClock(), ram_words=RAM_WORDS[machine])
        self.state = self.board.cpu.state
        self.strayed = False
        classify = self.board._classify_phys

        def watching_classify(pa: int):
            kind, addr = classify(pa)
            if kind == "io" or kind == "ram" and not (addr < CODE_END or DATA <= addr < DATA_END):
                self.strayed = True
            return kind, addr

        self.board._classify_phys = watching_classify

    def _bank(self, name: str):
        """(array, index) holding R0-R5 or a stack pointer right now."""
        st = self.state
        if name in ("KSP", "SSP", "USP"):
            mode = {"K": MD_KER, "S": MD_SUP, "U": MD_USR}[name[0]]
            return (st.R, Reg.SP) if mode == st.mode or not st.banked else (st.sps, mode)
        second_set = name[1] == "1"                       # R10-R15
        set_in_use = bool(st.psw.value & 0o4000)
        return (st.R if second_set == set_in_use else st.other_set), int(name[-1])

    def get(self, name: str) -> int:
        st, mmu = self.state, self.board.mmu
        if name == "PC":
            return st.R[Reg.PC]
        if name == "PSW":
            return st.psw.value
        if name in ("FPS", "FEC", "FEA"):
            return getattr(st.fp, name.lower())
        if name.startswith("FAC"):
            number = st.fp.ac[int(name[3])]
            return number >> 32 if name[4] == "H" else number & 0xFFFFFFFF
        if name == "CPUERR":
            return st.cpu_error
        if name[0] == "R" or name.endswith("SP"):
            bank, index = self._bank(name)
            return bank[index]
        assert mmu is not None
        if name == "MMR0":
            return mmu.mmr0 & mmu.model.mmr0_mask
        if name in PDRS:
            return mmu.pdr[PDRS[name]] & mmu.model.pdr_mask
        return getattr(mmu, name.lower())

    def set(self, name: str, value: int) -> None:
        st, mmu = self.state, self.board.mmu
        if name in ("FPS", "FEC", "FEA"):
            setattr(st.fp, name.lower(), value)
        elif name.startswith("FAC"):
            i, high = int(name[3]), name[4] == "H"
            old = st.fp.ac[i]
            st.fp.ac[i] = value << 32 | old & 0xFFFFFFFF if high else old >> 32 << 32 | value
        elif name == "CPUERR":
            st.cpu_error = value
        elif name[0] == "R" or name.endswith("SP"):
            bank, index = self._bank(name)
            bank[index] = value
        elif name not in ("MMR1", "MMR2"):                # those follow the instruction
            assert mmu is not None
            if name in PDRS:
                mmu.pdr[PDRS[name]] = value & mmu.model.pdr_mask
            elif name in PARS:
                mmu.par[PARS[name]] = value
            elif name == "MMR0":
                mmu.write_mmr0(value)
                mmu.trap_done()
            else:
                mmu.write_mmr3(value)

    def drop_unimplemented_bits(self, result: Result) -> None:
        """SIMH's register display includes PDR and MMR0 bits the CPU cannot see."""
        if self.board.mmu is None:
            return
        model = self.board.mmu.model
        for name in result.registers:
            if name in PDRS:
                result.registers[name] &= model.pdr_mask
            elif name == "MMR0":
                result.registers[name] &= model.mmr0_mask

    def _take(self, case: Case) -> Result:
        ram = self.board.ram
        return Result({name: self.get(name) for name in ["PC", *case.compared]},
                      [ram.read_word(a) for a in range(DATA, DATA_END, 2)])

    def _took_red_trap(self, traps: list[int]) -> bool:
        st = self.state
        return bool(traps and st.cpu_error & CPUERR_RED and not st.trap_requests & TRAP_RED)

    def run(self, case: Case) -> tuple[Result | None, bool]:
        """(result, trapped). The result is None if the case strayed."""
        board, st, ram = self.board, self.state, self.board.ram
        if board.mmu is not None:
            board.mmu.reset()
        for addr in range(0, HANDLERS_END, 2):
            ram.write_word(addr, 0 if addr < HANDLERS else BR_SELF)
        for vector in VECTORS:
            ram.write_word(vector, HANDLERS + vector)
            ram.write_word(vector + 2, case.handler_psw(vector))
        for start, words in ((CODE, case.code), (DATA, case.data)):
            for i, word in enumerate(words):
                ram.write_word(start + 2 * i, word)
        st.halted = st.waiting = False
        st.trap_requests = st.cpu_error = st.register_changes = st.instruction_pc = 0
        st.load_psw(case.registers["PSW"])
        for name, value in case.registers.items():
            if name != "PSW":
                self.set(name, value)
        st.R[Reg.PC] = CODE
        self.strayed = False
        traps = []
        trap_entry = board.trap_entry
        board.trap_entry = lambda vector: (traps.append(vector), trap_entry(vector))[1]
        board.cpu.step()
        while st.trap_requests and not st.halted and not self._took_red_trap(traps):
            board.cpu.step()
        # SIMH stops after a red zone trap; after others it has also run the
        # handler's first instruction.
        if traps and not self._took_red_trap(traps):
            board.cpu.step()
        board.trap_entry = trap_entry
        return (None if self.strayed else self._take(case)), bool(traps)


def _forgive_undefined(case: Case, result: Result, trapped: bool) -> None:
    """After an abort the pushed condition codes depend on how far the
    instruction got, which DEC leaves undefined. Clear them."""
    if trapped and result.registers["PC"] in (HANDLERS + 0o4, HANDLERS + 0o250):
        result.data = [word & ~CONDITION_CODES for word in result.data]
    for name in PDRS.keys() & result.registers.keys():
        pdr = result.registers[name]
        if pdr & PDR_ACF in (4, 5) and pdr & PDR_W:     # SIMH loses A on a trapped write
            result.registers[name] = pdr & ~PDR_A


def _describe(case: Case, ours: Result, simh: Result) -> str:
    def octal(words: list[int]) -> str:
        return " ".join(f"{w:06o}" for w in words)

    setup = " ".join(f"{name}={value:o}" for name, value in case.registers.items())
    changed = [f"{name}: eleven13 {value:o}, SIMH {simh.registers[name]:o}"
               for name, value in ours.registers.items() if value != simh.registers[name]]
    changed += [f"{DATA + 2 * i:o}: eleven13 {a:06o}, SIMH {b:06o}"
                for i, (a, b) in enumerate(zip(ours.data, simh.data, strict=True)) if a != b]
    return (f"\n{case.group}: code {octal(case.code[:4])}, vector PSW {case.vector_psw:o}"
            f"\n  {setup}"
            + "".join(f"\n    {line}" for line in changed))


def compare(machine: str, groups: Groups, script: Path) -> tuple[list[str], dict[str, int]]:
    """Descriptions of the cases that differ, and how many each group compared."""
    _rng.seed(SEED)
    cases = [_make_case(group, *groups[group]) for group in groups for _ in range(CASES_PER_GROUP)]
    emulator = Eleven13(machine)
    if emulator.board.mmu is not None:
        for case in cases:
            for name in PDRS.keys() & case.registers.keys():
                pdr = case.registers[name] & emulator.board.mmu.model.pdr_mask
                if name[1:] == "IPDR0" and pdr & PDR_ACF == 4 and case.registers[name] & 1:
                    pdr |= 2        # access 5 does not exist on the J-11: make it 6
                case.registers[name] = pdr
    simh = _run_simh(machine, cases, script)
    compared = dict.fromkeys(groups, 0)
    failures = []
    for case, (first, second) in zip(cases, simh, strict=True):
        for reference in (first, second):
            emulator.drop_unimplemented_bits(reference)
        mine, trapped = emulator.run(case)
        if mine is None:
            continue
        compared[case.group] += 1
        reference = second if trapped else first
        _forgive_undefined(case, mine, trapped)
        _forgive_undefined(case, reference, trapped)
        if mine != reference:
            failures.append(_describe(case, mine, reference))
    return failures, compared


def _groups_for(machine: str) -> Groups:
    profile = PROFILES[machine]
    groups = dict(INTEGER_GROUPS)
    if profile.has(CpuCap.FPU):
        groups |= FP_GROUPS
    if profile.has_mmu:
        groups |= MMU_GROUPS
    if profile.has_fis:
        groups |= FIS_GROUPS
    return groups


@pytest.mark.parametrize("machine", SIMH_SETUP)
def test_instructions_match_simh(machine: str, tmp_path: Path) -> None:
    failures, compared = compare(machine, _groups_for(machine), tmp_path / "cases.sim")
    assert min(compared.values()) > CASES_PER_GROUP // 3, compared   # the test still tests
    assert not failures, f"{len(failures)} mismatches, first 10:" + "".join(failures[:10])
