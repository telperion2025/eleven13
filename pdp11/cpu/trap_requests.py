# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
Trap requests: one bit per trap, highest priority first (bit 0). Instructions
and aborts set bits in CPUState.trap_requests; CPU.step then takes the most
important one through its vector and drops the requests it overrides.

Priorities and overrides follow the 11/70 handbook and SIMH's trap_vec and
trap_clear tables.
"""

from __future__ import annotations

TRAP_RED = 1 << 0            # kernel stack unusable
TRAP_ODD = 1 << 1            # odd address
TRAP_MME = 1 << 2            # memory management
TRAP_NXM = 1 << 3            # nothing answered at the address
TRAP_PRV = 1 << 5            # privileged instruction
TRAP_ILL = 1 << 6            # reserved instruction
TRAP_BPT = 1 << 7
TRAP_IOT = 1 << 8
TRAP_EMT = 1 << 9
TRAP_TRAP = 1 << 10
TRAP_TRC = 1 << 11           # trace (T bit)
TRAP_YEL = 1 << 12           # kernel stack below its limit
TRAP_PWRFL = 1 << 13
TRAP_FPE = 1 << 14           # floating-point exception

VECTOR_BUS_ERROR = 0o000004
VECTOR_RESERVED = 0o000010
VECTOR_TRACE = 0o000014      # shared by BPT and the T bit
VECTOR_IOT = 0o000020
VECTOR_POWER_FAIL = 0o000024
VECTOR_EMT = 0o000030
VECTOR_TRAP = 0o000034
VECTOR_PIRQ = 0o000240
VECTOR_FPE = 0o000244
VECTOR_MMU = 0o000250

# (request, vector, requests that taking it clears), highest priority first
TRAP_TABLE: tuple[tuple[int, int, int], ...] = (
    (TRAP_RED, VECTOR_BUS_ERROR, TRAP_RED | TRAP_YEL | TRAP_TRC | TRAP_ODD | TRAP_NXM),
    (TRAP_ODD, VECTOR_BUS_ERROR, TRAP_ODD | TRAP_YEL | TRAP_TRC),
    (TRAP_MME, VECTOR_MMU, TRAP_MME | TRAP_YEL | TRAP_TRC),
    (TRAP_NXM, VECTOR_BUS_ERROR, TRAP_NXM | TRAP_YEL | TRAP_TRC),
    (TRAP_PRV, VECTOR_BUS_ERROR, TRAP_PRV | TRAP_TRC),
    (TRAP_ILL, VECTOR_RESERVED, TRAP_ILL | TRAP_TRC),
    (TRAP_BPT, VECTOR_TRACE, TRAP_BPT | TRAP_TRC),
    (TRAP_IOT, VECTOR_IOT, TRAP_IOT | TRAP_TRC),
    (TRAP_EMT, VECTOR_EMT, TRAP_EMT | TRAP_TRC),
    (TRAP_TRAP, VECTOR_TRAP, TRAP_TRAP | TRAP_TRC),
    (TRAP_TRC, VECTOR_TRACE, TRAP_TRC),
    (TRAP_YEL, VECTOR_BUS_ERROR, TRAP_YEL),
    (TRAP_PWRFL, VECTOR_POWER_FAIL, TRAP_PWRFL),
    (TRAP_FPE, VECTOR_FPE, TRAP_FPE),
)
TRAP_ANY = sum(request for request, _, _ in TRAP_TABLE)

# CPU error register (177766) bits
CPUERR_RED = 0o004
CPUERR_YELLOW = 0o010
CPUERR_IO_TIMEOUT = 0o020    # nothing at an I/O page address
CPUERR_NXM = 0o040           # no memory at the address
CPUERR_ODD = 0o100
CPUERR_HALT = 0o200          # HALT outside kernel mode
