# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
MMU — 11/70 and 11/94 only (spec §5.7): 48 page registers (PAR/PDR pairs for
8 pages x I/D space x kernel, supervisor and user mode), the MMR0-MMR3 status
registers, and virtual -> 22-bit physical translation.

Register addresses (16-bit I/O-page convention; add 17600000 for the 22-bit
physical address):
    SIPDR 172200   SDPDR 172220   SIPAR 172240   SDPAR 172260
    KIPDR 172300   KDPDR 172320   KIPAR 172340   KDPAR 172360
    UIPDR 177600   UDPDR 177620   UIPAR 177640   UDPAR 177660
    MMR0  177572   MMR1  177574   MMR2  177576   MMR3  172516

Translation. VA<15:13> selects the page, VA<12:6> the 64-byte block in it:
    physical = (PAR << 6) + VA<12:0>
With MMR3 <4> (22-bit mapping) clear only 18 bits are used, and 760000-777777
is the I/O page. With the MMU off, 160000-177777 is the I/O page.

PDR: <2:0> access control, <3> expand down, <6> W (page written), <7> A
(access caused a trap or abort), <14:8> page length in blocks, compared with
VA<12:6>: a page that grows up faults above it, one that grows down below it.
Writing a PAR or its PDR clears A and W.

Access control codes:
    0 3 7   no access: abort
    1       read-only, and trap on read (11/70)
    2       read-only
    4       read/write, and trap on every access (11/70)
    5       read/write, and trap on write (11/70)
    6       read/write
The J-11 has only 0, 2, 4 (= no access) and 6; PDR bit 0 reads as zero.

An ABORT stops the instruction and always vectors through 250. A memory
management TRAP (codes 1, 4, 5) lets the instruction finish, then vectors
through 250, and only happens while MMR0 <9> is set. Bits <15:13> of MMR0
record the reason for an abort; while any is set, MMR0 <6:1> (the page), MMR1
and MMR2 are frozen, so that the operating system can restart the instruction:
MMR2 holds its address and MMR1 what it did to the registers so far, one byte
per register (<7:3> signed amount, <2:0> register number).

Instruction fetches, immediates, absolute addresses and index words come from
I space; other data comes from D space when MMR3 enables it for the mode.

References: PDP-11/70 Processor Handbook, chapter 6; SIMH pdp11_cpu.c, against
which tests/test_simh_compare.py checks this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pdp11.bus.abstract_bus import BusDevice, BusInit
from pdp11.cpu.registers import CPUState
from pdp11.cpu.trap_requests import TRAP_MME

WORD_MASK = 0o177777
PHYS_MASK = 0o17777777
IOPAGE_BASE = 0o17760000

# -- modes (PSW current/previous mode encoding) --------------------------------
MD_KER = 0
MD_SUP = 1
MD_USR = 3

# -- address spaces -------------------------------------------------------------
SPACE_I = 0
SPACE_D = 1

# -- MMR0 bits ------------------------------------------------------------------
MMR0_MME = 0o000001      # memory management enable
MMR0_PAGE = 0o000176     # mode, space and page of the aborted access
MMR0_IC = 0o000200       # instruction complete (0 while a trap is being taken)
MMR0_MAINT = 0o000400
MMR0_TENB = 0o001000     # memory management trap enable
MMR0_TRAP = 0o010000     # a memory management trap happened
MMR0_RO = 0o020000       # abort: write to a read-only page
MMR0_PL = 0o040000       # abort: page length
MMR0_NR = 0o100000       # abort: no access
MMR0_FREEZE = MMR0_RO | MMR0_PL | MMR0_NR
MMR0_WR = 0o171401       # bits that software can write

# -- MMR3 bits --------------------------------------------------------------------
MMR3_UDS = 0o001         # user D space
MMR3_SDS = 0o002         # supervisor D space
MMR3_KDS = 0o004         # kernel D space
MMR3_M22E = 0o020        # 22-bit mapping
MMR3_BME = 0o040         # Unibus map enable

# -- PDR bits ---------------------------------------------------------------------
PDR_ACF = 0o000007
PDR_ED = 0o000010
PDR_W = 0o000100
PDR_A = 0o000200
PDR_PLF = 0o077400

ACF_READ_WRITE = 6
ACF_READ_ONLY = 2

# -- APR window addresses (16-bit convention) -------------------------------------
APR_BLOCKS: tuple[tuple[int, int, int, bool], ...] = (
    # (base, space, mode, is_par)
    (0o172200, SPACE_I, MD_SUP, False), (0o172220, SPACE_D, MD_SUP, False),
    (0o172240, SPACE_I, MD_SUP, True), (0o172260, SPACE_D, MD_SUP, True),
    (0o172300, SPACE_I, MD_KER, False), (0o172320, SPACE_D, MD_KER, False),
    (0o172340, SPACE_I, MD_KER, True), (0o172360, SPACE_D, MD_KER, True),
    (0o177600, SPACE_I, MD_USR, False), (0o177620, SPACE_D, MD_USR, False),
    (0o177640, SPACE_I, MD_USR, True), (0o177660, SPACE_D, MD_USR, True),
)
MMR012_BASE = 0o177572
MMR3_BASE = 0o172516


@dataclass(frozen=True)
class MMUModel:
    """What differs between the 11/70's memory management and the J-11's."""
    has_traps: bool          # access codes 1/4/5 trap, and MMR2 records trap vectors
    pdr_mask: int            # implemented PDR bits
    mmr0_mask: int           # implemented MMR0 bits
    mmr3_mask: int           # implemented MMR3 bits


KB11_MMU = MMUModel(has_traps=True, pdr_mask=0o077717, mmr0_mask=0o171777, mmr3_mask=0o000067)
J11_MMU = MMUModel(has_traps=False, pdr_mask=0o177516, mmr0_mask=0o160177, mmr3_mask=0o000077)


class MMUAbort(BusInit):
    """An access the MMU refused. The CPU traps through 250."""

    def __init__(self, reason: int, va: int) -> None:
        self.reason = reason
        self.va = va
        kinds = [text for bit, text in ((MMR0_NR, "no access"), (MMR0_RO, "read-only"),
                                        (MMR0_PL, "page length")) if reason & bit]
        super().__init__(f"MMU abort ({', '.join(kinds)}) at virtual address {va:06o}",
                         request=TRAP_MME)


def apr_index(space: int, mode: int, page: int) -> int:
    """Position of a page register in MMU.par / MMU.pdr. It is also the value
    of MMR0 <6:1> after an abort on that page."""
    return mode << 4 | space << 3 | page


class MMU:
    """Page registers, MMR0-MMR3 and address translation. `state` supplies the
    current instruction's address and register changes for MMR2 and MMR1, and
    receives memory management trap requests."""

    def __init__(self, model: MMUModel = KB11_MMU, state: CPUState | None = None) -> None:
        self.model = model
        self._state = state if state is not None else CPUState(banked=True)
        self.par = [0] * 64                      # indexed by apr_index()
        self.pdr = [0] * 64
        self.mmr0 = 0
        self.mmr3 = 0
        self._frozen_mmr1 = 0
        self._frozen_mmr2 = 0

    # -- status registers ------------------------------------------------------
    @property
    def enabled(self) -> bool:
        return bool(self.mmr0 & MMR0_MME)

    @property
    def frozen(self) -> bool:
        """An abort is recorded and the software has not cleared it yet."""
        return bool(self.mmr0 & MMR0_FREEZE)

    @property
    def mmr1(self) -> int:
        """Register changes made by the current (or aborted) instruction."""
        return self._frozen_mmr1 if self.frozen else self._state.register_changes & WORD_MASK

    @property
    def mmr2(self) -> int:
        """Address of the current (or aborted) instruction."""
        return self._frozen_mmr2 if self.frozen else self._state.instruction_pc

    def _freeze(self) -> None:
        self._frozen_mmr1, self._frozen_mmr2 = self.mmr1, self.mmr2

    def write_mmr0(self, value: int) -> None:
        """Software write to MMR0."""
        new = (self.mmr0 & ~MMR0_WR) | (value & self.model.mmr0_mask & MMR0_WR)
        if new & MMR0_FREEZE and not self.frozen:
            self._freeze()
        self.mmr0 = new

    def write_mmr3(self, value: int) -> None:
        self.mmr3 = value & self.model.mmr3_mask

    def trap_entry(self, vector: int) -> None:
        """A trap or interrupt sequence starts (11/70): MMR2 holds the vector
        and "instruction complete" is off until trap_done()."""
        if self.model.has_traps:
            self._state.instruction_pc = vector
            self.mmr0 &= ~MMR0_IC

    def trap_done(self) -> None:
        self.mmr0 |= MMR0_IC

    def reset(self) -> None:
        """The RESET instruction turns memory management off. The page registers
        keep their contents."""
        self.mmr0 = 0
        self.mmr3 = 0

    def dspace_enabled(self, mode: int) -> bool:
        bit = {MD_KER: MMR3_KDS, MD_SUP: MMR3_SDS, MD_USR: MMR3_UDS}.get(mode, 0)
        return bool(self.mmr3 & bit)

    # -- translation -----------------------------------------------------------
    def translate(self, va: int, mode: int, *, is_instruction: bool = False,
                  is_write: bool = False) -> int:
        """Physical address for a 16-bit virtual address, or MMUAbort."""
        mmr3 = self.mmr3
        if not self.mmr0 & MMR0_MME:
            return va if va < 0o160000 else va | 0o17600000
        index = mode << 4 | va >> 13
        if not is_instruction and mmr3 & (MMR3_KDS, MMR3_SDS, 0, MMR3_UDS)[mode]:
            index |= 8
        pdr = self.pdr[index]
        access = pdr & PDR_ACF
        if access != ACF_READ_WRITE and (is_write or access != ACF_READ_ONLY):
            self._check_access(va, index, is_write)
        block = va & 0o17700
        length = (pdr & PDR_PLF) >> 2
        if block < length if pdr & PDR_ED else block > length:
            self._abort(MMR0_PL, va, index)
        if is_write:
            self.pdr[index] |= PDR_W
        pa = ((self.par[index] << 6) + (va & 0o17777)) & PHYS_MASK
        if not mmr3 & MMR3_M22E:
            pa &= 0o777777
            if pa >= 0o760000:
                pa |= 0o17000000
        return pa

    def _check_access(self, va: int, index: int, is_write: bool) -> None:
        """Access codes other than plain read/write: trap, abort, or allow."""
        pdr = self.pdr[index]
        access = pdr & PDR_ACF
        if self.model.has_traps and access in ((4, 5) if is_write else (1, 4)):
            self.pdr[index] |= PDR_A
            if self.mmr0 & MMR0_TENB:
                if not self.frozen:
                    self.mmr0 = (self.mmr0 & ~MMR0_PAGE) | index << 1
                self.mmr0 |= MMR0_TRAP
                self._state.trap_requests |= TRAP_MME
            return
        if access == 5 and self.model.has_traps:
            return                                   # reads of a trap-on-write page
        reason = MMR0_RO if is_write and access in (1, 2) else MMR0_NR
        block, length = va & 0o17700, (pdr & PDR_PLF) >> 2
        if block < length if pdr & PDR_ED else block > length:
            reason |= MMR0_PL
        self._abort(reason, va, index)

    def _abort(self, reason: int, va: int, index: int) -> None:
        if not self.frozen:
            self._freeze()
            self.mmr0 = (self.mmr0 & ~MMR0_PAGE) | index << 1
        self.mmr0 |= reason
        self.pdr[index] |= PDR_A
        raise MMUAbort(reason, va)

    # -- snapshot contract (§15) -------------------------------------------------
    def serialize(self) -> dict[str, Any]:
        return {"mmr0": self.mmr0, "mmr3": self.mmr3, "frozen_mmr1": self._frozen_mmr1,
                "frozen_mmr2": self._frozen_mmr2, "par": list(self.par), "pdr": list(self.pdr)}

    def deserialize(self, state: dict[str, Any]) -> None:
        for key in ("mmr0", "mmr3", "frozen_mmr1", "frozen_mmr2", "par", "pdr"):
            if key not in state:
                raise ValueError(f"MMU snapshot missing {key!r}")
        if len(state["par"]) != 64 or len(state["pdr"]) != 64:
            raise ValueError("MMU snapshot has the wrong number of page registers")
        self.mmr0, self.mmr3 = state["mmr0"], state["mmr3"]
        self._frozen_mmr1, self._frozen_mmr2 = state["frozen_mmr1"], state["frozen_mmr2"]
        self.par, self.pdr = list(state["par"]), list(state["pdr"])


class _MMUBase(BusDevice):
    """Common byte/word plumbing for MMU register windows."""

    def __init__(self, mmu: MMU) -> None:
        self._mmu = mmu

    def read_byte(self, offset: int) -> int:
        word = self.read_word(offset & ~1)
        return word >> 8 if offset & 1 else word & 0o377

    def write_byte(self, offset: int, value: int) -> None:
        word = self.read_word(offset & ~1)
        if offset & 1:
            self.write_word(offset & ~1, (word & 0o377) | (value & 0o377) << 8)
        else:
            self.write_word(offset, (word & 0o177400) | (value & 0o377))

    def serialize(self) -> dict[str, Any]:
        return {}                       # the snapshot stores the MMU itself (§15)

    def deserialize(self, state: dict[str, Any]) -> None:
        pass


class MMR012Window(_MMUBase):
    """MMR0-MMR2 at 177572-177576. MMR1 and MMR2 are read-only."""

    window_size = 0o6
    name = "MMR0-2"

    def read_word(self, offset: int) -> int:
        mmu = self._mmu
        if offset < 2:
            return mmu.mmr0 & mmu.model.mmr0_mask
        return mmu.mmr1 if offset < 4 else mmu.mmr2

    def write_word(self, offset: int, value: int) -> None:
        if offset < 2:
            self._mmu.write_mmr0(value)


class MMR3Window(_MMUBase):
    """MMR3 at 172516: D-space enables, 22-bit mapping, Unibus map enable."""

    window_size = 0o2
    name = "MMR3"

    def read_word(self, offset: int) -> int:
        return self._mmu.mmr3

    def write_word(self, offset: int, value: int) -> None:
        self._mmu.write_mmr3(value)

    def write_byte(self, offset: int, value: int) -> None:
        if not offset & 1:              # the high byte is not implemented
            self._mmu.write_mmr3(value)


class APRWindow(_MMUBase):
    """Eight page registers (PARs or PDRs) for one mode and space."""

    window_size = 0o20

    def __init__(self, mmu: MMU, space: int, mode: int, is_par: bool,
                 base: int) -> None:
        super().__init__(mmu)
        self._first = apr_index(space, mode, 0)
        self._is_par = is_par
        self.base = base
        mode_name = {MD_KER: "K", MD_SUP: "S", MD_USR: "U"}[mode]
        self.name = f"{'PAR' if is_par else 'PDR'}{'ID'[space]}{mode_name}"

    def read_word(self, offset: int) -> int:
        index = self._first + (offset >> 1)
        if self._is_par:
            return self._mmu.par[index]
        return self._mmu.pdr[index] & self._mmu.model.pdr_mask

    def write_word(self, offset: int, value: int) -> None:
        mmu = self._mmu
        index = self._first + (offset >> 1)
        if self._is_par:
            mmu.par[index] = value & WORD_MASK
            mmu.pdr[index] &= ~(PDR_A | PDR_W)
        else:
            mmu.pdr[index] = value & mmu.model.pdr_mask & ~(PDR_A | PDR_W)
