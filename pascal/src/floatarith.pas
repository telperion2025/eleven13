{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ FP11 floating-point registers and arithmetic. The instructions are in unit
  CpuFloat; the FIS instructions of the 11/03 (unit CpuEis) share the arithmetic.

  A number is held in 64 bits, first memory word at the top:
      <63> sign   <62:55> exponent, excess 128   <54:0> fraction
  The fraction has a hidden leading 1, so the value is 0.1fff... * 2**(exp-128).
  F format is the top 32 bits, with the rest zero. An exponent of 0 means zero,
  whatever the other bits say; with the sign set it is the "undefined variable".

  Arithmetic keeps 3 guard bits and rounds half up (away from zero), or truncates
  when FPS <5> is set. A result that is out of range is zero, unless its trap is
  enabled: then it is the correct fraction with an exponent that has wrapped
  around.

  Counterpart of pdp11/cpu/fp11.py. }
unit FloatArith;

{$mode objfpc}{$H+}

interface

uses StateIO;

const
  FPS_C   = &000001;
  FPS_V   = &000002;
  FPS_Z   = &000004;
  FPS_N   = &000010;
  FPS_T   = &000040;    { truncate instead of round }
  FPS_L   = &000100;    { long (32-bit) integer operands }
  FPS_D   = &000200;    { double precision }
  FPS_IC  = &000400;    { interrupt on conversion error }
  FPS_IV  = &001000;    { interrupt on overflow }
  FPS_IU  = &002000;    { interrupt on underflow }
  FPS_IUV = &004000;    { interrupt on undefined variable }
  FPS_ID  = &040000;    { interrupt disable (all FP exceptions) }
  FPS_ER  = &100000;    { error }
  FPS_CC  = FPS_N or FPS_Z or FPS_V or FPS_C;
  FPS_RW  = FPS_ER or FPS_ID or FPS_IUV or FPS_IU or FPS_IV or FPS_IC
            or FPS_D or FPS_L or FPS_T or FPS_CC;

  { Exception codes }
  FEC_OP    = &2;       { illegal opcode or accumulator }
  FEC_DZRO  = &4;       { divide by zero }
  FEC_ICVT  = &6;       { integer conversion error }
  FEC_OVFLO = &10;
  FEC_UNFLO = &12;
  FEC_UNDFV = &14;      { undefined variable }

  FP_SIGN  = qword(1) shl 63;
  FP_BIAS  = &200;

type
  TFloatUnit = class
  private
    FTrapRequests: PLongint;      { where to ask for a trap }
    function Pack(Sign: qword; Exp: longint; Fraction: qword; MayRound: boolean;
      out Overflow: longint): qword;
    procedure Product(A, B: qword; out Sign: qword; out Exp: longint; out Fraction: qword);
  public
    Fps: longint;                 { status register }
    Fec: longint;                 { code of the last exception }
    Fea: longint;                 { address of the instruction that caused it }
    Ac: array[0..5] of qword;
    InstructionPc: longint;       { address of the instruction being executed }
    constructor Create(ATrapRequests: PLongint);
    procedure State(Archive: TStateArchive);

    { Report an exception. False: its FPS enable bit is off, so it is ignored and
      the caller supplies a zero result. Otherwise it is recorded, and traps
      unless FPS <14> disables all FP traps. }
    function RaiseException(Code: longint): boolean;
    procedure SetCc(Number: qword; Overflow: longint = 0);

    { Accumulators. An F result leaves the low half alone. }
    function Load(Number: integer; IsDouble: boolean): qword; inline;
    procedure Store(Number: integer; Value: qword; IsDouble: boolean); inline;

    { Overflow is FPS_V or 0. }
    function Add(A, B: qword; out Overflow: longint): qword;
    function Subtract(A, B: qword; out Overflow: longint): qword;
    function Multiply(A, B: qword; out Overflow: longint): qword;
    { MODf: the integer and fraction parts of A * B }
    procedure MultiplySplit(A, B: qword; out IntegerPart, FractionPart: qword;
      out Overflow: longint);
    { The caller has checked that B is not zero. }
    function Divide(A, B: qword; out Overflow: longint): qword;
    { Round a D number to F precision. }
    function RoundToF(Number: qword; out Overflow: longint): qword;
    { Condition codes of Source - Number }
    function CompareCc(Source, Number: qword): longint;
    { Value is a two's complement integer, left-justified in 32 bits. }
    function FromInteger(Value: longword; IsLong: boolean): qword;
    { The fraction is dropped; an integer that does not fit becomes 0. }
    function ToInteger(Number: qword; IsLong: boolean; out Fits: boolean): longword;
  end;

{ Biased exponent field; 0 means that the number is zero. }
function FpExponent(Number: qword): longint; inline;

implementation

const
  F_PART   = qword($FFFFFFFF00000000);
  FRACTION_MASK = (qword(1) shl 55) - 1;
  HIDDEN   = qword(1) shl 55;
  GUARD    = 3;
  TOP      = HIDDEN shl GUARD;       { leading bit of a normalised guarded fraction }
  CARRY    = TOP shl 1;

function FpExponent(Number: qword): longint; inline;
begin
  Result := longint(Number shr 55) and &377;
end;

constructor TFloatUnit.Create(ATrapRequests: PLongint);
begin
  FTrapRequests := ATrapRequests;
end;

procedure TFloatUnit.State(Archive: TStateArchive);
begin
  Archive.Int('fps', Fps);
  Archive.Int('fec', Fec);
  Archive.Int('fea', Fea);
  Archive.Quads('ac', Ac);
end;

function TFloatUnit.RaiseException(Code: longint): boolean;
var
  Enable: longint;
begin
  case Code of
    FEC_ICVT: Enable := FPS_IC;
    FEC_OVFLO: Enable := FPS_IV;
    FEC_UNFLO: Enable := FPS_IU;
    FEC_UNDFV: Enable := FPS_IUV;
  else
    Enable := 0;                     { always counts }
  end;
  if (Enable <> 0) and (Fps and Enable = 0) then
    exit(false);
  Fps := Fps or FPS_ER;
  Fec := Code;
  Fea := InstructionPc;
  if Fps and FPS_ID = 0 then
    FTrapRequests^ := FTrapRequests^ or 1 shl 14;      { TRAP_FPE }
  Result := true;
end;

procedure TFloatUnit.SetCc(Number: qword; Overflow: longint);
begin
  Fps := (Fps and not FPS_CC) or Overflow;
  if Number and FP_SIGN <> 0 then
    Fps := Fps or FPS_N;
  if FpExponent(Number) = 0 then
    Fps := Fps or FPS_Z;
end;

function TFloatUnit.Load(Number: integer; IsDouble: boolean): qword;
begin
  Result := Ac[Number];
  if not IsDouble then
    Result := Result and F_PART;
end;

procedure TFloatUnit.Store(Number: integer; Value: qword; IsDouble: boolean);
begin
  if IsDouble then
    Ac[Number] := Value
  else
    Ac[Number] := (Value and F_PART) or (Ac[Number] and not F_PART);
end;

{ Round a normalised guarded fraction and assemble the number. }
function TFloatUnit.Pack(Sign: qword; Exp: longint; Fraction: qword; MayRound: boolean;
  out Overflow: longint): qword;
begin
  Overflow := 0;
  if MayRound and (Fps and FPS_T = 0) then
  begin
    if Fps and FPS_D <> 0 then
      inc(Fraction, 1 shl 2)
    else
      inc(Fraction, qword(1) shl 34);
    if Fraction and CARRY <> 0 then
    begin
      Fraction := Fraction shr 1;
      inc(Exp);
    end;
  end;
  Result := Sign or qword(Exp and &377) shl 55 or (Fraction shr GUARD and FRACTION_MASK);
  if Exp > &377 then
  begin
    Overflow := FPS_V;
    if not RaiseException(FEC_OVFLO) then
      Result := 0;
  end
  else if (Exp <= 0) and not RaiseException(FEC_UNFLO) then
    Result := 0;
end;

{ Shift a non-zero guarded fraction left until its top bit is set. }
procedure Normalise(var Exp: longint; var Fraction: qword);
var
  Shift: longint;
begin
  Shift := 58 - longint(BsrQWord(Fraction));
  dec(Exp, Shift);
  Fraction := Fraction shl Shift;
end;

function TFloatUnit.Add(A, B: qword; out Overflow: longint): qword;
var
  Swap, Fraction, Smaller: qword;
  Exp, Distance: longint;
begin
  Overflow := 0;
  if A and not FP_SIGN < B and not FP_SIGN then
  begin
    Swap := A;
    A := B;
    B := Swap;
  end;                                       { A is now the larger }
  Exp := FpExponent(A);
  if Exp = 0 then
    exit(0);
  Distance := Exp - FpExponent(B);
  if (FpExponent(B) = 0) or (Distance >= 60) then
    exit(A);
  Fraction := (A and FRACTION_MASK or HIDDEN) shl GUARD;
  Smaller := (B and FRACTION_MASK or HIDDEN) shl GUARD shr Distance;
  if (A xor B) and FP_SIGN <> 0 then
  begin
    dec(Fraction, Smaller);
    if Fraction = 0 then
      exit(0);
    Normalise(Exp, Fraction);
  end
  else
  begin
    inc(Fraction, Smaller);
    if Fraction and CARRY <> 0 then
    begin
      Fraction := Fraction shr 1;
      inc(Exp);
    end;
  end;
  Result := Pack(A and FP_SIGN, Exp, Fraction, true, Overflow);
end;

function TFloatUnit.Subtract(A, B: qword; out Overflow: longint): qword;
begin
  if FpExponent(B) <> 0 then
    B := B xor FP_SIGN;
  Result := Add(A, B, Overflow);
end;

{ A * B shr 56, where the result fits in 64 bits }
function MultiplyHigh(A, B: qword): qword;
var
  LowLow, LowHigh, HighLow, Middle, Hi, Lo: qword;
begin
  LowLow := (A and $FFFFFFFF) * (B and $FFFFFFFF);
  LowHigh := (A and $FFFFFFFF) * (B shr 32);
  HighLow := (A shr 32) * (B and $FFFFFFFF);
  Middle := (LowLow shr 32) + (LowHigh and $FFFFFFFF) + (HighLow and $FFFFFFFF);
  Lo := (Middle shl 32) or (LowLow and $FFFFFFFF);
  Hi := (A shr 32) * (B shr 32) + (LowHigh shr 32) + (HighLow shr 32) + (Middle shr 32);
  Result := (Hi shl 8) or (Lo shr 56);
end;

{ A * B, both not zero, with a normalised guarded fraction }
procedure TFloatUnit.Product(A, B: qword; out Sign: qword; out Exp: longint; out Fraction: qword);
begin
  Exp := FpExponent(A) + FpExponent(B) - FP_BIAS;
  Fraction := MultiplyHigh(A and FRACTION_MASK or HIDDEN,
    (B and FRACTION_MASK or HIDDEN) shl GUARD);
  if Fraction and TOP = 0 then
  begin
    Fraction := Fraction shl 1;
    dec(Exp);
  end;
  Sign := (A xor B) and FP_SIGN;
end;

function TFloatUnit.Multiply(A, B: qword; out Overflow: longint): qword;
var
  Sign, Fraction: qword;
  Exp: longint;
begin
  Overflow := 0;
  if (FpExponent(A) = 0) or (FpExponent(B) = 0) then
    exit(0);
  Product(A, B, Sign, Exp, Fraction);
  Result := Pack(Sign, Exp, Fraction, true, Overflow);
end;

procedure TFloatUnit.MultiplySplit(A, B: qword; out IntegerPart, FractionPart: qword;
  out Overflow: longint);
var
  Sign, Fraction, FractionBits: qword;
  Exp, IntegerBits, SmallExp, Ignored: longint;
begin
  Overflow := 0;
  IntegerPart := 0;
  FractionPart := 0;
  if (FpExponent(A) = 0) or (FpExponent(B) = 0) then
    exit;
  Product(A, B, Sign, Exp, Fraction);
  if Exp <= FP_BIAS then                             { all fraction }
  begin
    FractionPart := Pack(Sign, Exp, Fraction, true, Overflow);
    exit;
  end;
  if Fps and FPS_D <> 0 then
    IntegerBits := 56
  else
    IntegerBits := 24;
  if Exp > FP_BIAS + IntegerBits then                { all integer }
  begin
    IntegerPart := Pack(Sign, Exp, Fraction, false, Overflow);
    exit;
  end;
  FractionBits := Fraction and ((CARRY - 1) shr (Exp - FP_BIAS));
  if FractionBits <> 0 then
  begin
    SmallExp := FP_BIAS;
    dec(Fraction, FractionBits);
    FractionBits := FractionBits shl (Exp - FP_BIAS);
    Normalise(SmallExp, FractionBits);
    FractionPart := Pack(Sign, SmallExp, FractionBits, true, Ignored);
  end;
  IntegerPart := Pack(Sign, Exp, Fraction, false, Overflow);
end;

function TFloatUnit.Divide(A, B: qword; out Overflow: longint): qword;
var
  Remainder, Divisor, Quotient: qword;
  Exp, Bits, i: longint;
begin
  Overflow := 0;
  if FpExponent(A) = 0 then
    exit(0);
  Exp := FpExponent(A) - FpExponent(B) + FP_BIAS + 1;
  if Fps and FPS_D <> 0 then
    Bits := 59                                       { quotient bits developed }
  else
    Bits := 27;
  Remainder := A and FRACTION_MASK or HIDDEN;
  Divisor := B and FRACTION_MASK or HIDDEN;
  Quotient := 0;
  for i := 1 to Bits do
  begin
    Quotient := Quotient shl 1;
    if Remainder >= Divisor then
    begin
      dec(Remainder, Divisor);
      Quotient := Quotient or 1;
    end;
    Remainder := Remainder shl 1;
  end;
  Quotient := Quotient shl (59 - Bits);
  if Quotient and TOP = 0 then
  begin
    Quotient := Quotient shl 1;
    dec(Exp);
  end;
  Result := Pack((A xor B) and FP_SIGN, Exp, Quotient, true, Overflow);
end;

function TFloatUnit.RoundToF(Number: qword; out Overflow: longint): qword;
begin
  Overflow := 0;
  {$push}{$Q-}{$R-}
  Result := Number + qword(1) shl 31;
  {$pop}
  if (Result xor Number) and FP_SIGN <> 0 then       { carried out of the exponent }
  begin
    Result := Result xor FP_SIGN;
    Overflow := FPS_V;
    if not RaiseException(FEC_OVFLO) then
      Result := 0;
  end;
end;

function TFloatUnit.CompareCc(Source, Number: qword): longint;
var
  Negative: boolean;
begin
  if Source = Number then
    exit(FPS_Z);
  Negative := Source and FP_SIGN <> 0;
  if ((Source xor Number) and FP_SIGN = 0) and (Number <> 0) and (Source < Number) then
    Negative := not Negative;
  if Negative then
    Result := FPS_N
  else
    Result := 0;
end;

function TFloatUnit.FromInteger(Value: longword; IsLong: boolean): qword;
var
  Sign, Magnitude: qword;
  Shift, Exp, Ignored: longint;
begin
  if Value = 0 then
    exit(0);
  Sign := 0;
  Magnitude := Value;
  if Value and $80000000 <> 0 then
  begin
    Sign := FP_SIGN;
    Magnitude := (qword(1) shl 32) - Value;
  end;
  Shift := 31 - longint(BsrQWord(Magnitude));
  if IsLong then
    Exp := FP_BIAS + 32 - Shift
  else
    Exp := FP_BIAS + 16 - Shift;
  Result := Sign or qword(Exp) shl 55 or (Magnitude shl Shift shl 24 and FRACTION_MASK);
  if Fps and (FPS_D or FPS_T) = 0 then
    Result := RoundToF(Result, Ignored);
end;

function TFloatUnit.ToInteger(Number: qword; IsLong: boolean; out Fits: boolean): longword;
var
  Size, Shift: longint;
  Magnitude, Limit: qword;
begin
  if IsLong then
    Size := 32
  else
    Size := 16;
  Shift := FpExponent(Number) - FP_BIAS;
  Fits := true;
  if Shift <= 0 then
    exit(0);
  Fits := false;
  if Shift > Size then
    exit(0);
  Magnitude := (Number and FRACTION_MASK or HIDDEN) shr (56 - Shift);
  Limit := qword(1) shl (Size - 1);
  if Number and FP_SIGN <> 0 then
    inc(Limit);
  if Magnitude >= Limit then
    exit(0);
  Fits := true;
  if Number and FP_SIGN <> 0 then
    Magnitude := (qword(1) shl Size - Magnitude) and (qword(1) shl Size - 1);
  Result := longword(Magnitude shl (32 - Size));
end;

end.
