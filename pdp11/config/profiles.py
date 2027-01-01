# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
Machine profiles: the single source of truth for per-model differences.

A MachineProfile describes a machine as a parts list — CPU capability
flags, bus type, memory size, presence of MMU/FPU/CIS — and the bus-error
model (§5.5). Nothing in cpu/ or bus/ may hard-code a model check; every
behavioral difference flows through these flags.

Capability tags (instruction availability, §5.3 of the spec):
    BASE  — instructions present on every PDP-11 including the 11/20
    EIS   — MUL/DIV/ASH/ASHC and FIS (KEF11 on the 11/03, stock on 70/94)
    CIS   — commercial instruction set (string ops)
    FPU   — FP11/Floating-point instructions
    MMU   — supervisor/MMU-dependent instructions
    MPS   — MTPS/MFPS byte access to the PSW (11/03 and 11/94)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto


class CpuCap(Enum):
    """Instruction-set capability tags checked by the decoder before execute."""
    BASE = auto()   # every machine has these, including the bare 11/20
    EIS = auto()    # MUL/DIV/ASH/ASHC (+ FIS on LSI-11 with KEF11)
    CIS = auto()    # LOCC/SKPC/MOVC-style string instructions
    FPU = auto()    # FP11/FPJ floating-point set
    MMU = auto()    # supervisor/MMU-dependent instructions
    MPS = auto()    # MTPS/MFPS (LSI-11 and J-11; the 11/70 lacks them)


class BusType(Enum):
    """Physical bus, which selects the arbitration module (bus/*.py)."""
    UNIBUS = auto()   # 11/20, 11/70
    QBUS = auto()     # 11/03 (16/18-bit), 11/94 (22-bit, asynchronous)
    MASSBUS = auto()  # 11/70 only — always paired with a Unibus host


class BusErrorModel(Enum):
    """
    Per-machine semantics on nonexistent memory / odd-address word access.

    UNIBUS_TIMEOUT      clean timeout -> trap through vector 000004 (11/20, 11/70)
    LSI11_TOLERANT      KD11-F quirk set: non-uniform odd-word behavior,
                        nonexistent-memory behavior depends on backplane
                        configuration (11/03) — see §5.5 errata notes
    DCJ11_STRICT        J-11 bus timeouts with micro-trap format (11/94)
    """
    UNIBUS_TIMEOUT = auto()   # 11/20, 11/70
    LSI11_TOLERANT = auto()   # 11/03 (KD11-F quirk set, §5.5)
    DCJ11_STRICT = auto()     # 11/94 (J-11 micro-trap format)


class StackLimit(Enum):
    """What the CPU checks when the kernel stack grows down (cpu/traps.py)."""
    NONE = auto()       # 11/03
    FIXED = auto()      # 11/20, 11/94: trap below 400
    REGISTER = auto()   # 11/70: stack limit register, with a red zone


@dataclass(frozen=True)
class MachineProfile:
    """Immutable description of one emulated machine. Selected at launch."""

    key: str                                   # canonical CLI name: "11/03", "11/20", ...
    cpu_name: str                             # e.g. "KD11-B" — documentation only
    caps: frozenset[CpuCap]                   # instruction capabilities actually fitted
    bus: BusType                              # primary system bus
    has_mmu: bool                             # False on 11/03 and 11/20
    has_fpu: bool                             # FP11 fitted? (11/70 optional, 11/94 on-chip)
    has_fis: bool                             # KEF11 FIS (0o075xxx) fitted? (11/03 only)
    physical_bits: int                        # 16 (11/20), 18 (11/03), 22 (11/70, 11/94)
    max_ram_words: int                        # physical RAM ceiling in 16-bit words
    bus_error_model: BusErrorModel            # §5.5 divergence
    power_on_pc: int                         # octal PC at power-on (§13)
    iopage_base: int                         # octal start of the I/O page window
    default_devices: tuple[str, ...] = field(default_factory=tuple)  # module names to attach
    late_register_source: bool = False        # source register read after dest side effects
    psw_mask: int = 0o377                      # implemented PSW bits
    stack_limit: StackLimit = StackLimit.NONE
    has_rtt: bool = True                       # RTT fitted, and RTI traces immediately
    has_switch_register: bool = False          # console switches/display at 177570
    psw_write_sets_t: bool = False             # writing 177776 can change the T bit
    jump_uses_incremented: bool = False        # JMP/JSR (R)+ go to R after the increment
    swab_clears_v: bool = True
    register_jump_vector: int = 0o10           # trap for JMP/JSR to a register
    cpu_type: int | None = None                # MFPT result; None: MFPT is reserved

    def has(self, cap: CpuCap) -> bool:
        """True if this machine was configured with the given capability."""
        return cap in self.caps


PROFILES: dict[str, MachineProfile] = {
    # --- PDP-11/20: the original, non-microcoded machine -----------------
    # No EIS/CIS/FPU/MMU: those opcodes trap as reserved through 000010.
    # Flat 16-bit addressing, no MMU.
    "11/20": MachineProfile(
        key="11/20", cpu_name="KD11-B",
        caps=frozenset({CpuCap.BASE}),
        bus=BusType.UNIBUS, has_mmu=False, has_fpu=False, has_fis=False,
        physical_bits=16, max_ram_words=0o70000,          # 56 KB below the I/O page
        bus_error_model=BusErrorModel.UNIBUS_TIMEOUT,
        power_on_pc=0o000000,                              # no ROM: console-switch load (§13)
        iopage_base=0o177600,
        default_devices=("dl11_console", "kw11l", "pc11"),
        late_register_source=True,
        stack_limit=StackLimit.FIXED, has_rtt=False, has_switch_register=True,
        psw_write_sets_t=True, jump_uses_incremented=True, swab_clears_v=False,
        register_jump_vector=0o4,
    ),
    # --- PDP-11/03 (LSI-11): Q-Bus, microcoded; EIS only with the KEF11 --
    "11/03": MachineProfile(
        key="11/03", cpu_name="KD11-F (LSI-11)",
        caps=frozenset({CpuCap.BASE, CpuCap.EIS, CpuCap.MPS}),        # KEF11 assumed fitted
        bus=BusType.QBUS, has_mmu=False, has_fpu=False, has_fis=True,
        physical_bits=18, max_ram_words=0o100000,         # 64 KB
        bus_error_model=BusErrorModel.LSI11_TOLERANT,
        power_on_pc=0o173000,                             # boot ROM search (§13)
        iopage_base=0o177600,
        # M4 adds "dz11" (§7 P1 for 03/70/94; §12 M4) — see docs/acceptance-checklist.md
        default_devices=("dl11_console", "kw11l", "dz11", "rx11", "rk11_rk05"),
        register_jump_vector=0o4,
    ),
    # --- PDP-11/70: Unibus + Massbus, 22-bit, 3-mode MMU, FP11 -----------
    "11/70": MachineProfile(
        key="11/70", cpu_name="KD11-Z",
        caps=frozenset({CpuCap.BASE, CpuCap.EIS, CpuCap.FPU, CpuCap.MMU}),
        bus=BusType.UNIBUS, has_mmu=True, has_fpu=True, has_fis=False,   # FP11 assumed fitted
        physical_bits=22, max_ram_words=0o10000000,      # 4 MB = full 22-bit space (M5 fix)
        bus_error_model=BusErrorModel.UNIBUS_TIMEOUT,
        power_on_pc=0o173000,                             # M9312 boot ROM (§13)
        iopage_base=0o177600,
        default_devices=("dl11_console", "kw11l", "rh70_rp", "tm11"),
        psw_mask=0o174377, stack_limit=StackLimit.REGISTER, has_switch_register=True,
    ),
    # --- PDP-11/94 (DCJ-11): fastest PDP-11; everything on-chip ---------
    "11/94": MachineProfile(
        key="11/94", cpu_name="DCJ-11 (J-11)",
        caps=frozenset({CpuCap.BASE, CpuCap.EIS, CpuCap.CIS, CpuCap.FPU, CpuCap.MMU,
                        CpuCap.MPS}),
        bus=BusType.QBUS, has_mmu=True, has_fpu=True, has_fis=False,
        physical_bits=22, max_ram_words=0o10000000,       # 4 MB; async Q22-CD mapping (M5 fix)
        bus_error_model=BusErrorModel.DCJ11_STRICT,
        power_on_pc=0o173000,
        iopage_base=0o177600,
        default_devices=("dl11_console", "kw11l", "rk11_rk05", "tqk11"),
        late_register_source=True,
        psw_mask=0o174777, stack_limit=StackLimit.FIXED, cpu_type=5,
    ),
}
