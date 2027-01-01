# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
FP11 floating-point arithmetic and registers (spec §5.8). The instruction group
is in cpu/instructions/fp11.py; FIS (cpu/instructions/eis.py) shares the
arithmetic.

A floating-point number is held as one 64-bit integer, first memory word at the
top:
    <63> sign   <62:55> exponent, excess 128   <54:0> fraction
The fraction has a hidden leading 1, so the value is 0.1fff... * 2**(exp-128).
F format is the top 32 bits, with the rest zero. An exponent of 0 means zero,
whatever the other bits say; with the sign set it is the "undefined variable".

In memory the word with the sign and exponent comes FIRST (lowest address).

Arithmetic keeps 3 guard bits and rounds half up (away from zero), or truncates
when FPS <5> is set. Each operation returns (result, FPS V bit). A result that
is out of range is zero, unless its trap is enabled: then it is the correct
fraction with an exponent that has wrapped around.

Follows SIMH pdp11_fp.c, against which tests/test_simh_compare.py checks it.
"""

from __future__ import annotations

from typing import Any

# -- FPS bits --------------------------------------------------------------------
FPS_C = 0o000001
FPS_V = 0o000002
FPS_Z = 0o000004
FPS_N = 0o000010
FPS_T = 0o000040      # truncate instead of round
FPS_L = 0o000100      # long (32-bit) integer operands
FPS_D = 0o000200      # double precision
FPS_IC = 0o000400     # interrupt on conversion error
FPS_IV = 0o001000     # interrupt on overflow
FPS_IU = 0o002000     # interrupt on underflow
FPS_IUV = 0o004000    # interrupt on undefined variable
FPS_ID = 0o040000     # interrupt disable (all FP exceptions)
FPS_ER = 0o100000     # error
FPS_CC = FPS_N | FPS_Z | FPS_V | FPS_C
FPS_RW = (FPS_ER | FPS_ID | FPS_IUV | FPS_IU | FPS_IV | FPS_IC
          | FPS_D | FPS_L | FPS_T | FPS_CC)

# -- FP exception codes ------------------------------------------------------------
FEC_OP = 0o2          # illegal opcode or accumulator
FEC_DZRO = 0o4        # divide by zero
FEC_ICVT = 0o6        # integer conversion error
FEC_OVFLO = 0o10      # overflow
FEC_UNFLO = 0o12      # underflow
FEC_UNDFV = 0o14      # undefined variable

# Exceptions that only count when their FPS bit is set. The others always count.
_ENABLED_BY = {FEC_ICVT: FPS_IC, FEC_OVFLO: FPS_IV, FEC_UNFLO: FPS_IU, FEC_UNDFV: FPS_IUV}

SIGN = 1 << 63
F_PART = 0xFFFFFFFF << 32        # the bits an F number uses
FRACTION = (1 << 55) - 1
HIDDEN = 1 << 55
BIAS = 0o200
GUARD = 3
TOP = HIDDEN << GUARD            # leading bit of a normalised guarded fraction
MASK64 = (1 << 64) - 1

Result = tuple[int, int]         # (number, FPS_V or 0)


def exponent(number: int) -> int:
    """Biased exponent field; 0 means the number is zero."""
    return number >> 55 & 0o377


class FP11:
    """The FP11 processor state: FPS/FEC/FEA plus six 64-bit accumulators."""

    def __init__(self) -> None:
        self.fps = 0
        self.fec = 0                     # code of the last exception
        self.fea = 0                     # address of the instruction that caused it
        self.ac: list[int] = [0] * 6
        self.instruction_pc = 0          # address of the instruction being executed
        self.trap_requested = False      # an exception wants a trap through 244

    # -- snapshot contract (§15) ---------------------------------------------
    def serialize(self) -> dict[str, Any]:
        """FPS/FEC/FEA + the six 64-bit accumulators, JSON-safe."""
        return {"fps": self.fps, "fec": self.fec, "fea": self.fea, "ac": list(self.ac)}

    def deserialize(self, state: dict[str, Any]) -> None:
        """Restore FP11 state; validates the schema keys (§15 contract)."""
        for key in ("fps", "fec", "fea", "ac"):
            if key not in state:
                raise ValueError(f"FP11 snapshot missing {key!r}")
        if len(state["ac"]) != 6:
            raise ValueError("FP11 snapshot must hold exactly 6 accumulators")
        self.fps, self.fec, self.fea = state["fps"], state["fec"], state["fea"]
        self.ac = [int(a) for a in state["ac"]]

    # -- status --------------------------------------------------------------
    def exception(self, code: int) -> bool:
        """Report an exception. Returns False when its FPS enable bit is off: it
        is then ignored and the caller supplies a zero result. Otherwise it is
        recorded, and traps unless FPS <14> disables all FP traps."""
        enable = _ENABLED_BY.get(code)
        if enable is not None and not self.fps & enable:
            return False
        self.fps |= FPS_ER
        self.fec = code
        self.fea = self.instruction_pc
        if not self.fps & FPS_ID:
            self.trap_requested = True
        return True

    def set_cc(self, number: int, overflow: int = 0) -> None:
        """Set the FPS condition codes from a result."""
        self.fps = (self.fps & ~FPS_CC) | overflow \
            | (FPS_N if number & SIGN else 0) | (0 if exponent(number) else FPS_Z)

    # -- accumulators ----------------------------------------------------------
    def load(self, ac: int, double: bool) -> int:
        """Read an accumulator in the given precision."""
        return self.ac[ac] if double else self.ac[ac] & F_PART

    def store(self, ac: int, number: int, double: bool) -> None:
        """Write an accumulator. An F result leaves the low half alone."""
        self.ac[ac] = number if double else (number & F_PART) | (self.ac[ac] & ~F_PART)

    # -- arithmetic ------------------------------------------------------------
    def _pack(self, sign: int, exp: int, fraction: int, *, may_round: bool = True) -> Result:
        """Round a normalised guarded fraction and assemble the number."""
        if may_round and not self.fps & FPS_T:
            fraction += 1 << 2 if self.fps & FPS_D else 1 << 34
            if fraction & TOP << 1:
                fraction >>= 1
                exp += 1
        number = sign | (exp & 0o377) << 55 | (fraction >> GUARD & FRACTION)
        if exp > 0o377:
            return (number if self.exception(FEC_OVFLO) else 0), FPS_V
        if exp <= 0 and not self.exception(FEC_UNFLO):
            return 0, 0
        return number, 0

    @staticmethod
    def _normalise(exp: int, fraction: int) -> tuple[int, int]:
        """Shift a non-zero guarded fraction left until its top bit is set."""
        shift = TOP.bit_length() - fraction.bit_length()
        return exp - shift, fraction << shift

    def add(self, a: int, b: int) -> Result:
        if a & ~SIGN < b & ~SIGN:
            a, b = b, a                              # a is now the larger
        exp_a, exp_b = exponent(a), exponent(b)
        if not exp_a:
            return 0, 0
        distance = exp_a - exp_b
        if not exp_b or distance >= 60:
            return a, 0
        fraction = (a & FRACTION | HIDDEN) << GUARD
        smaller = (b & FRACTION | HIDDEN) << GUARD >> distance
        if (a ^ b) & SIGN:
            fraction -= smaller
            if not fraction:
                return 0, 0
            exp_a, fraction = self._normalise(exp_a, fraction)
        else:
            fraction += smaller
            if fraction & TOP << 1:
                fraction >>= 1
                exp_a += 1
        return self._pack(a & SIGN, exp_a, fraction)

    def subtract(self, a: int, b: int) -> Result:
        return self.add(a, b ^ SIGN if exponent(b) else b)

    @staticmethod
    def _product(a: int, b: int) -> tuple[int, int, int]:
        """(sign, exponent, normalised guarded fraction) of a*b, both non-zero."""
        exp = exponent(a) + exponent(b) - BIAS
        fraction = (a & FRACTION | HIDDEN) * ((b & FRACTION | HIDDEN) << GUARD) >> 56
        if not fraction & TOP:
            fraction <<= 1
            exp -= 1
        return (a ^ b) & SIGN, exp, fraction

    def multiply(self, a: int, b: int) -> Result:
        if not exponent(a) or not exponent(b):
            return 0, 0
        return self._pack(*self._product(a, b))

    def multiply_split(self, a: int, b: int) -> tuple[int, int, int]:
        """MODf: (integer part, fraction part, V) of a*b."""
        if not exponent(a) or not exponent(b):
            return 0, 0, 0
        sign, exp, product = self._product(a, b)
        if exp <= BIAS:                              # all fraction
            fraction, overflow = self._pack(sign, exp, product)
            return 0, fraction, overflow
        if exp > BIAS + (56 if self.fps & FPS_D else 24):    # all integer
            integer, overflow = self._pack(sign, exp, product, may_round=False)
            return integer, 0, overflow
        fraction_bits = product & ((TOP << 1) - 1 >> exp - BIAS)
        fraction = 0
        if fraction_bits:
            fraction, _ = self._pack(sign, *self._normalise(BIAS, fraction_bits << exp - BIAS))
        integer, overflow = self._pack(sign, exp, product - fraction_bits, may_round=False)
        return integer, fraction, overflow

    def divide(self, a: int, b: int) -> Result:
        """a / b. The caller has checked that b is not zero."""
        if not exponent(a):
            return 0, 0
        exp = exponent(a) - exponent(b) + BIAS + 1
        bits = 59 if self.fps & FPS_D else 27        # quotient bits developed
        quotient = ((a & FRACTION | HIDDEN) << bits - 1) // (b & FRACTION | HIDDEN) << 59 - bits
        if not quotient & TOP:
            quotient <<= 1
            exp -= 1
        return self._pack((a ^ b) & SIGN, exp, quotient)

    def round_to_f(self, number: int) -> Result:
        """Round a D number to F precision."""
        rounded = number + (1 << 31)
        if (rounded ^ number) & SIGN:                # carried out of the exponent
            rounded = (rounded ^ SIGN) & MASK64
            return (rounded if self.exception(FEC_OVFLO) else 0), FPS_V
        return rounded, 0

    def compare_cc(self, source: int, ac: int) -> int:
        """Condition codes of source - ac."""
        if source == ac:
            return FPS_Z
        negative = bool(source & SIGN)
        if not (source ^ ac) & SIGN and ac and source < ac:
            negative = not negative
        return FPS_N if negative else 0

    # -- integer conversion ------------------------------------------------------
    def from_integer(self, value: int, is_long: bool) -> int:
        """Number for a two's complement integer, left-justified in 32 bits."""
        if not value:
            return 0
        sign = 0
        if value & 0x80000000:
            sign, value = SIGN, (1 << 32) - value
        shift = 32 - value.bit_length()
        exp = BIAS + (32 if is_long else 16) - shift
        number = sign | exp << 55 | (value << shift << 24 & FRACTION)
        if not self.fps & (FPS_D | FPS_T):
            number, _ = self.round_to_f(number)
        return number

    def to_integer(self, number: int, is_long: bool) -> tuple[int, bool]:
        """(two's complement integer left-justified in 32 bits, fits). The
        fraction is dropped; an integer that does not fit becomes 0."""
        size = 32 if is_long else 16
        shift = exponent(number) - BIAS
        if shift <= 0:
            return 0, True
        if shift > size:
            return 0, False
        magnitude = (number & FRACTION | HIDDEN) >> 56 - shift
        negative = bool(number & SIGN)
        if magnitude >= (1 << size - 1) + negative:
            return 0, False
        value = -magnitude if negative else magnitude
        return (value << 32 - size) & 0xFFFFFFFF, True
