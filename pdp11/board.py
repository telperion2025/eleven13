# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
SystemBoard — assembles the machine from its profile (spec §4.2).

The board is the single MemoryInterface the CPU talks to (§4.2). Two
addressing regimes, selected by profile.has_mmu (never by a profile.key
check, §19.1):

- Flat (11/03, 11/20): CPU addresses are physical bus addresses (16/18-bit),
  RAM below the I/O page, the IOPPage at the top 8 KB of the 16-bit window
  (0o160000-0o177777 for all profiles — see docs/acceptance-checklist.md),
  the PSW register window at 0o177776-0o177777.
- MMU-mapped (11/70, 11/94 — M5/M6): CPU addresses are 16-bit VIRTUAL.
  board.read_word/write_word/read_byte/write_byte translate through
  cpu/mmu.py (mode from the PSW, I-space for instruction fetches via the
  `fetch` flag — §5.7 "instruction fetch must not touch the D-space map")
  to 22-bit physical, then route: RAM, the boot ROM window, or the I/O
  page. On 22-bit machines the I/O page lives at physical 0o17760000+ (the
  top 8 KB of the 22-bit space); with the MMU off, the top 8 KB of the 16-bit
  virtual space maps there (cpu/mmu.py).

Devices never see virtual addresses: DMA transfers go through the board's
DMA faces — `dma_host` (18-bit Unibus address, through the Unibus map when
MMR3 BME is set — map_registers.py) for Unibus/Q-Bus NPR devices, and
`massbus_host` (22-bit physical direct, RH70 BAE:BA) for Massbus (§6.1).
Both count one bus cycle per word into cycles_used (§5.6).

Bus-error behavior is profile-driven (§5.5): the UNIBUS_TIMEOUT model
(odd-address word access, nonexistent memory, unassigned I/O window) raises
BusInit, which the CPU core routes to vector 000004; MMU page faults raise
MMUAbort (a BusInit subclass, cpu/mmu.py), which goes to vector 000250. On the
LSI-11 (LSI11_TOLERANT) a word access ignores address bit 0 (nonexistent
memory traps cleanly; backplane-dependent variants are flagged §22.1). DCJ11_STRICT
(M6, 11/94 J-11) is implemented: strict timeout raising BusInit on nonexistent
memory AND on odd-address word access; micro-trap format differences vs the 11/70 are
flagged §22.4.
"""

from __future__ import annotations

from typing import Any, NoReturn

from pdp11.bus.abstract_bus import BusDevice, BusInit
from pdp11.bus.qbus import QBus
from pdp11.bus.unibus import Unibus
from pdp11.config.profiles import BusErrorModel, BusType, CpuCap, MachineProfile
from pdp11.cpu import interrupts
from pdp11.cpu.control_registers import (
    CPU_REGISTERS_BASE,
    SWITCH_REGISTER_BASE,
    CPURegisters,
    SwitchRegister,
)
from pdp11.cpu.core import CPU
from pdp11.cpu.mmu import (
    APR_BLOCKS,
    J11_MMU,
    KB11_MMU,
    MMR012_BASE,
    MMR3_BASE,
    MMR3_BME,
    MMU,
    APRWindow,
    MMR012Window,
    MMR3Window,
)
from pdp11.cpu.registers import PSW, Reg
from pdp11.cpu.trap_requests import CPUERR_NXM, CPUERR_ODD, TRAP_NXM, TRAP_ODD
from pdp11.cpu.traps import check_stack
from pdp11.memory.io_page import IOPPage
from pdp11.memory.map_registers import (
    MAP_WINDOW_BASE,
    Q22_MAP_WINDOW_BASE,
    Q22Map,
    UnibusMap,
)
from pdp11.memory.ram import RAM
from pdp11.memory.rom import ROM
from pdp11.system_clock import SystemClock

WORD_MASK = 0o177777


class PSWWindow(BusDevice):
    """The PSW as an I/O-page register at octal 177776 (low byte 177777),
    per §17.6. Only the 11/20 lets a write here change the T bit."""

    window_size = 2
    name = "PSW"

    def __init__(self, cpu: CPU, profile: MachineProfile) -> None:
        self._cpu = cpu
        self._profile = profile

    def read_word(self, offset: int) -> int:
        """Read the PSW word (offset 0 = 177776)."""
        return self._cpu.state.psw.value

    def write_word(self, offset: int, value: int) -> None:
        """Write the PSW word."""
        state = self._cpu.state
        if not self._profile.psw_write_sets_t:
            value = (value & ~PSW.T) | (state.psw.value & PSW.T)
        state.load_psw(value)

    def read_byte(self, offset: int) -> int:
        """Byte read: offset 0 = condition byte, offset 1 = mode/IPL byte."""
        v = self._cpu.state.psw.value
        return v & 0o377 if offset == 0 else (v >> 8) & 0o377

    def write_byte(self, offset: int, value: int) -> None:
        """Byte write to either PSW half (the classic way to set IPL)."""
        psw = self._cpu.state.psw.value
        if offset == 0:
            self.write_word(0, (psw & 0o177400) | value)
        else:
            self.write_word(0, (psw & 0o377) | value << 8)

    def serialize(self) -> dict[str, Any]:
        """PSW state for snapshots (§15)."""
        return {"psw": self._cpu.state.psw.value}

    def deserialize(self, state: dict[str, Any]) -> None:
        """Restore PSW state; validates the schema key."""
        if "psw" not in state:
            raise ValueError("PSW snapshot missing 'psw' key")
        self._cpu.state.psw.value = state["psw"]


ROM_WINDOW_BYTES = 0o1000        # 173000-173777, one boot PROM window (§13)


class _DMAFace:
    """The DMAHost face a DMA device drives its transfers through (§5.5/§6.1).

    use_map=True applies the 11/70 Unibus map to 18-bit Unibus addresses
    (when MMR3 BME is set); use_map=False passes the address through as a
    direct physical address (RH70 Massbus BAE:BA, 22-bit). Every word moved
    costs one bus cycle, counted in board.cycles_used (§5.6).
    """

    def __init__(self, board: SystemBoard, use_map: bool) -> None:
        self._board = board
        self._use_map = use_map

    def _pa(self, addr: int) -> int:
        b = self._board
        if self._use_map and b.map is not None:
            if isinstance(b.map, Q22Map):
                return b.map.translate(addr)      # Q22-CD map: always in use (M6)
            if b.mmu is not None and (b.mmu.mmr3 & MMR3_BME):
                return b.map.translate(addr & 0o777777)
        return addr & b._addr_mask

    def read_word(self, addr: int) -> int:
        b = self._board
        b.cycles_used += 1                      # one stolen cycle per word (§5.5)
        return b._route_read_word(self._pa(addr))

    def write_word(self, addr: int, value: int) -> None:
        b = self._board
        b.cycles_used += 1
        b._route_write_word(self._pa(addr), value)

    def read_byte(self, addr: int) -> int:
        b = self._board
        b.cycles_used += 1                      # one stolen cycle per byte
        return b._route_read_byte(self._pa(addr))

    def write_byte(self, addr: int, value: int) -> None:
        b = self._board
        b.cycles_used += 1
        b._route_write_byte(self._pa(addr), value & 0o377)


class SystemBoard:
    """The assembled machine: CPU + RAM + I/O page + devices, acting as the
    single MemoryInterface the CPU talks to (§4.2). Flat mode on 11/03/20;
    MMU-mapped 22-bit mode on 11/70/94 (M5/M6, profile.has_mmu)."""

    def __init__(self, profile: MachineProfile, clock: SystemClock,
                 ram_words: int | None = None) -> None:
        self.profile = profile
        self.clock = clock
        bits = profile.physical_bits
        self._addr_mask = (1 << bits) - 1
        # RAM size: profile ceiling clipped to the space below the I/O page.
        # 16/18-bit machines clip at the 16-bit I/O window (0o177600 bytes);
        # 22-bit machines clip at the top 8 KB of the 22-bit physical space.
        if bits > 18:
            ram_ceiling = ((1 << bits) - 0o20000) >> 1
        else:
            ram_ceiling = profile.iopage_base >> 1
        words = ram_words if ram_words is not None else min(profile.max_ram_words, ram_ceiling)
        self.ram = RAM(words)
        # The I/O page is the TOP 8 KB of the 16-bit window (0o160000-0o177777,
        # §6.2; documented in docs/acceptance-checklist.md). On 22-bit machines
        # the physical I/O page is the top 8 KB of the 22-bit space.
        self._io_base = 0o160000 if bits <= 18 else (1 << bits) - 0o20000
        self.io_page = IOPPage(0o160000)       # 16-bit-convention register map
        self.rom: ROM | None = None            # boot PROM overlay (§13)
        self.rom_base = 0
        # M2: Unibus machines get a real Unibus arbiter (NPR/BR daisy chain,
        # §6.1); the board's device list IS the backplane slot order.
        # M4: Q-Bus machines get the BIAK/BDMG arbiter (qbus.py).
        self.unibus: Unibus | None = (
            Unibus(profile.physical_bits) if profile.bus is BusType.UNIBUS else None)
        self.qbus: QBus | None = (
            QBus(profile.physical_bits) if profile.bus is BusType.QBUS else None)
        arbiter = self.unibus if self.unibus is not None else self.qbus
        self.devices: list[BusDevice] = arbiter.devices if arbiter is not None else []
        self.cpu = CPU(profile, clock)
        self.cpu.bus = self                    # the single MemoryInterface (§4.2)
        self.cpu.devices = self.devices
        if not profile.has(CpuCap.MPS) or profile.has_mmu:
            # the LSI-11 has no PSW address, only MTPS/MFPS; software probes for this
            self.io_page.attach(0o177776, PSWWindow(self.cpu, profile))
        self.cycles_used = 0                   # bus transfers this instruction (§5.6)
        # M5: MMU + Unibus map on has_mmu profiles; register windows attach
        # into the I/O page (addresses in cpu/mmu.py docstring).
        # M6: on the 22-bit Q-Bus profile (11/94) the Q22-CD map replaces the
        # Unibus map.
        is_j11 = profile.bus_error_model is BusErrorModel.DCJ11_STRICT
        self.mmu: MMU | None = (
            MMU(J11_MMU if is_j11 else KB11_MMU, self.cpu.state) if profile.has_mmu else None)
        self.map: UnibusMap | Q22Map | None = None
        if profile.has_mmu:
            if profile.bus is BusType.UNIBUS:
                self.map = UnibusMap()
            elif bits > 18:
                self.map = Q22Map()
        if self.mmu is not None:
            self.io_page.attach(MMR012_BASE, MMR012Window(self.mmu))
            self.io_page.attach(MMR3_BASE, MMR3Window(self.mmu))
            for base, space, mode, is_par in APR_BLOCKS:
                self.io_page.attach(base, APRWindow(self.mmu, space, mode, is_par, base))
            if isinstance(self.map, UnibusMap):
                self.io_page.attach(MAP_WINDOW_BASE, self.map)
            elif isinstance(self.map, Q22Map):
                self.io_page.attach(Q22_MAP_WINDOW_BASE, self.map)
        self.cpu_registers: CPURegisters | None = None
        if self.mmu is not None:
            self.cpu_registers = CPURegisters(self.cpu.state, self.ram.window_size, is_j11=is_j11)
            self.io_page.attach(CPU_REGISTERS_BASE, self.cpu_registers)
        self.switch_register: SwitchRegister | None = None
        if profile.has_switch_register:
            self.switch_register = SwitchRegister()
            self.io_page.attach(SWITCH_REGISTER_BASE, self.switch_register)
        # DMA faces for devices (§6.1): Unibus/Q-Bus NPR (map applied) and
        # Massbus (direct 22-bit physical).
        self.dma_host = _DMAFace(self, use_map=True)
        self.massbus_host = _DMAFace(self, use_map=False)
        # Power-on state (§13): registers and PSW cleared, PC from the profile
        # (11/20: 000000 — console-switch load; others: the 173000 boot ROM).
        self.cpu.state.R[Reg.PC] = profile.power_on_pc & WORD_MASK

    # -- MemoryInterface (§4.2) ---------------------------------------------
    def begin_instruction(self) -> None:
        """Reset the per-instruction bus-cycle counter; called by CPU.step."""
        self.cycles_used = 0

    def attach_rom(self, base: int, rom: ROM) -> None:
        """Overlay a boot PROM at octal `base` (M9312 window 173000, §13)."""
        self.rom = rom
        self.rom_base = base

    # -- virtual -> physical translation (M5, §5.7) ---------------------------
    def _va_to_pa(self, va: int, *, fetch: bool, mode: int | None,
                  is_write: bool) -> int:
        """Translate a CPU virtual address to physical. Flat when the profile
        has no MMU. `fetch` selects I-space (instruction fetches never touch
        the D-space map, §5.7); `mode` overrides the PSW current mode
        (MFPI/MTPI previous-space, trap vectors and stacks)."""
        if self.mmu is None:
            return va
        cm = self.cpu.state.psw.value >> 14 if mode is None else mode
        return self.mmu.translate(va, cm, is_instruction=fetch, is_write=is_write)

    # -- physical routing -------------------------------------------------------
    def _classify_phys(self, pa: int) -> tuple[str, int]:
        """Route a physical address: ('rom'|'io'|'ram'|'none', device addr)."""
        if pa >= self._io_base:
            addr = 0o160000 + (pa - self._io_base)
            if self.rom is not None:
                offset = addr - self.rom_base
                # A real PROM window is 256 words. A 512-word image reaches 174777, which
                # is where the RL11 lives, so past that point an attached device wins.
                if 0 <= offset < len(self.rom.data) * 2 and (
                        offset < ROM_WINDOW_BYTES or not self.io_page.is_assigned(addr)):
                    return "rom", offset
            return "io", addr
        if pa < self.ram.window_size:
            return "ram", pa
        return "none", pa

    def _bus_error(self, addr: int, is_word: bool) -> NoReturn:
        """Apply the profile's bus_error_model (§5.5). UNIBUS_TIMEOUT raises
        BusInit (-> vector 000004 in the CPU); the LSI-11/DCJ-11 quirk sets must
        not be guessed here (§19.10, §22.1)."""
        model = self.profile.bus_error_model
        odd = is_word and bool(addr & 1)
        request = TRAP_ODD if odd else TRAP_NXM
        cpu_error = CPUERR_ODD if odd else CPUERR_NXM
        if model is BusErrorModel.UNIBUS_TIMEOUT:
            kind = "odd-address word access" if odd else "nonexistent memory"
            raise BusInit(f"Unibus timeout ({kind}) at octal {oct(addr)}",
                          request=request, cpu_error=cpu_error)
        if model is BusErrorModel.LSI11_TOLERANT:
            # nonexistent memory on the LSI-11 depends on backplane config
            # (§5.5); v1 models a clean Q-Bus timeout — flagged §22.1
            raise BusInit(f"Q-Bus timeout (nonexistent memory) at octal {oct(addr)}",
                          request=request, cpu_error=cpu_error)
        if model is BusErrorModel.DCJ11_STRICT:
            # J-11 (11/94, M6): strict timeout on nonexistent memory AND on
            # odd-address word access (no byte-split quirk); the micro-trap
            # format differences vs the 11/70 are flagged §22.4
            kind = "odd-address word access" if odd else "nonexistent memory"
            raise BusInit(f"J-11 bus timeout ({kind}) at octal {oct(addr)}",
                          request=request, cpu_error=cpu_error)
        raise NotImplementedError(f"§5.5 bus_error_model {model.name}")

    def _route_read_word(self, pa: int) -> int:
        """Read a 16-bit word at physical address `pa` (no cycle count — the
        caller charges it)."""
        pa &= self._addr_mask
        kind, addr = self._classify_phys(pa)
        if kind == "rom":
            return self.rom.read_word(addr) if self.rom else 0
        if kind == "ram":
            return self.ram.read_word(addr)
        if kind == "io":
            return self.io_page.read_word(addr)
        self._bus_error(pa, is_word=True)

    def _route_write_word(self, pa: int, value: int) -> None:
        pa &= self._addr_mask
        kind, addr = self._classify_phys(pa)
        if kind == "rom":
            if self.rom:
                self.rom.write_word(addr, value)   # PROMs ignore writes
        elif kind == "ram":
            self.ram.write_word(addr, value)
        elif kind == "io":
            self.io_page.write_word(addr, value)
        else:
            self._bus_error(pa, is_word=True)

    def _route_read_byte(self, pa: int) -> int:
        pa &= self._addr_mask
        kind, addr = self._classify_phys(pa)
        if kind == "rom":
            return self.rom.read_byte(addr) if self.rom else 0
        if kind == "ram":
            return self.ram.read_byte(addr)
        if kind == "io":
            return self.io_page.read_byte(addr)
        self._bus_error(pa, is_word=False)

    def _route_write_byte(self, pa: int, value: int) -> None:
        pa &= self._addr_mask
        kind, addr = self._classify_phys(pa)
        if kind == "rom":
            if self.rom:
                self.rom.write_byte(addr, value)   # ignored
        elif kind == "ram":
            self.ram.write_byte(addr, value)
        elif kind == "io":
            self.io_page.write_byte(addr, value)
        else:
            self._bus_error(pa, is_word=False)

    def _odd_address(self, va: int) -> int:
        """A word access at an odd address traps, except on the LSI-11, which
        ignores address bit 0."""
        if self.profile.bus_error_model is not BusErrorModel.LSI11_TOLERANT:
            self._bus_error(va, is_word=True)
        return va - 1

    # -- CPU-facing bus (virtual on MMU machines) -------------------------------
    def _va_mask(self) -> int:
        """CPU address width: 16-bit virtual on MMU machines, else the full
        physical bus width (16-bit 11/20, 18-bit 11/03)."""
        return WORD_MASK if self.mmu is not None else self._addr_mask

    def read_word(self, addr: int, *, fetch: bool = False, mode: int | None = None,
                  modify: bool = False) -> int:
        """Read a 16-bit word. On MMU machines `addr` is virtual: `fetch`
        selects I-space. `modify` means a write to the same operand follows, so
        write access is checked now. One bus cycle per transfer (§5.6)."""
        va = addr & self._va_mask()
        self.cycles_used += 1
        if va & 1:
            va = self._odd_address(va)
        pa = self._va_to_pa(va, fetch=fetch, mode=mode, is_write=modify)
        return self._route_read_word(pa)

    def write_word(self, addr: int, value: int, *, fetch: bool = False,
                   mode: int | None = None) -> None:
        """Write a 16-bit word (virtual on MMU machines). One bus cycle."""
        va = addr & self._va_mask()
        self.cycles_used += 1
        if va & 1:
            va = self._odd_address(va)
        pa = self._va_to_pa(va, fetch=fetch, mode=mode, is_write=True)
        self._route_write_word(pa, value)

    def read_byte(self, addr: int, *, fetch: bool = False, mode: int | None = None,
                  modify: bool = False) -> int:
        """Read an 8-bit byte — legal on either half of any word (§6.2)."""
        va = addr & self._va_mask()
        self.cycles_used += 1
        pa = self._va_to_pa(va, fetch=fetch, mode=mode, is_write=modify)
        return self._route_read_byte(pa)

    def write_byte(self, addr: int, value: int, *, fetch: bool = False,
                   mode: int | None = None) -> None:
        """Write an 8-bit byte, either half-word (DL11 console, RX01, §6.2)."""
        va = addr & self._va_mask()
        self.cycles_used += 1
        pa = self._va_to_pa(va, fetch=fetch, mode=mode, is_write=True)
        self._route_write_byte(pa, value)

    # -- console access ----------------------------------------------------------
    def examine_word(self, addr: int, *, fetch: bool = False) -> int:
        """Read a word the way the CPU would see it, for the console and the
        debugger: the program's MMU status registers and flags stay as they were."""
        if self.mmu is None:
            return self.read_word(addr, fetch=fetch)
        state = self.cpu.state
        saved, requests = self.mmu.serialize(), state.trap_requests
        try:
            return self.read_word(addr, fetch=fetch)
        finally:
            self.mmu.deserialize(saved)
            state.trap_requests = requests

    # -- trap and reset hooks for the CPU ----------------------------------------
    def check_stack(self, sp: int) -> None:
        """SP was decremented: apply the kernel stack limit."""
        check_stack(self.cpu, sp)

    def trap_entry(self, vector: int) -> None:
        """A trap sequence starts: memory management records the vector."""
        if self.mmu is not None:
            self.mmu.trap_entry(vector)

    def trap_done(self) -> None:
        """The trap sequence finished."""
        if self.mmu is not None:
            self.mmu.trap_done()

    def reset_cpu_registers(self) -> None:
        """RESET instruction: memory management off, PIRQ and stack limit clear."""
        if self.mmu is not None:
            self.mmu.reset()
        if self.cpu_registers is not None:
            self.cpu_registers.reset()

    # -- device attachment (M2+) ---------------------------------------------
    def attach_device(self, address: int, device: BusDevice) -> None:
        """Attach a device window at octal `address` and plug it into the next
        backplane slot (slot order = daisy-chain priority, §6.1)."""
        self.io_page.attach(address, device)
        if self.unibus is not None:
            self.unibus.attach(device)
        elif self.qbus is not None:
            self.qbus.attach(device)
        else:
            self.devices.append(device)

    # -- bus arbitration face for the CPU (§6.1: the CPU asks the bus) ---------
    def poll_interrupt(self) -> tuple[int, int] | None:
        """BR/BG daisy-chain grant: (vector, ipl) or None. On Unibus machines
        the Unibus arbiter decides; other buses fall back to a plain
        slot-order scan until their modules land (M4/M6)."""
        if self.unibus is not None:
            return self.unibus.grant_interrupt()
        if self.qbus is not None:
            return self.qbus.grant_interrupt()
        return interrupts.pending(self.devices)

    def acknowledge_interrupt(self, vector: int) -> None:
        """Interrupt acknowledge: the granted device stops requesting (§6.1)."""
        arbiter = self.unibus if self.unibus is not None else self.qbus
        if arbiter is not None:
            arbiter.acknowledge_interrupt(vector)

    def service_dma(self) -> int:
        """NPR cycle stealing at word granularity (§5.5/§6.1): grant the bus
        to the first DMA-requesting slot and let it run one transfer step.
        Every word it moves through the DMA face is already counted in
        cycles_used by the routing layer; the return value is the number
        of stolen cycles to charge to the current instruction (≥ 1)."""
        arbiter = self.unibus if self.unibus is not None else self.qbus
        if arbiter is None:
            return 0
        dev = arbiter.grant_dma()
        if dev is None:
            return 0
        before = self.cycles_used
        dev.tick()                            # the device moves its data via its DMA face
        return max(1, self.cycles_used - before)   # one cycle per word, at least one
