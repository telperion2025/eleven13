{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ The extended instruction set (MUL, DIV, ASH, ASHC, XOR, SOB, SXT) and the
  floating instruction set of the 11/03 (FADD, FSUB, FMUL, FDIV).

  Results in a register pair have the high word in the lower register. With an odd
  register only the low word is kept.

  Counterpart of pdp11/cpu/instructions/eis.py. }
unit CpuEis;

{$mode objfpc}{$H+}

interface

uses Cpu;

procedure DefineEisInstructions(C: TCpu);

implementation

uses Profiles, Bus, CpuState, FloatArith;

procedure SetCodes(C: TCpu; Negative, Zero, Overflow, Carry: boolean);
begin
  C.State.Psw := (C.State.Psw and not PSW_CC)
    or ord(Negative) shl 3 or ord(Zero) shl 2 or ord(Overflow) shl 1 or ord(Carry);
end;

{ The register in bits <8:6> }
function RegisterField(C: TCpu): longint; inline;
begin
  Result := C.Op shr 6 and 7;
end;

{ The source operand, with its sign }
function SignedSource(C: TCpu): longint;
var
  Spec: longint;
begin
  Spec := C.Op and &77;
  Result := smallint(C.ReadOperand(Spec, C.OperandAddress(Spec, false), false));
end;

{ N = bit 31 of the product, C = it does not fit in 16 bits }
procedure Mul(C: TCpu);
var
  Reg, Source, Product: longint;
begin
  Reg := RegisterField(C);
  Source := SignedSource(C);
  Product := smallint(C.State.R[Reg]) * Source;
  if not odd(Reg) then
    C.State.R[Reg] := Product shr 16;
  C.State.R[Reg or 1] := Product and &177777;
  SetCodes(C, Product < 0, Product = 0, false, (Product < -32768) or (Product > 32767));
end;

{ On an error the registers stay as they were. }
procedure Div_(C: TCpu);
var
  Reg, Divisor: longint;
  Dividend, Quotient: int64;
begin
  Reg := RegisterField(C);
  Divisor := SignedSource(C);
  Dividend := longint(C.State.R[Reg] shl 16 or C.State.R[Reg or 1]);
  if Divisor = 0 then
  begin
    SetCodes(C, false, true, true, true);
    exit;
  end;
  Quotient := Dividend div Divisor;
  if (Quotient < -32768) or (Quotient > 32767) then
  begin
    SetCodes(C, Quotient < 0, false, true, false);
    exit;
  end;
  C.State.R[Reg] := Quotient and &177777;
  C.State.R[Reg or 1] := (Dividend - Quotient * Divisor) and &177777;
  SetCodes(C, Quotient < 0, Quotient = 0, false, false);
end;

{ Arithmetic shift of a number of Bits bits. Count is the 6-bit field: 0-37 shift
  left, 40-77 shift right by 40-1. C is the last bit shifted out. On a left shift V
  says that a bit shifted out differs from the new sign. }
function ArithmeticShift(Value: int64; Bits, Count: longint; out Carry, Overflow: boolean): int64;
var
  Mask, Sign, Lost, AllSign: int64;
  Width: longint;
begin
  Mask := int64(1) shl Bits - 1;
  Sign := int64(1) shl (Bits - 1);
  Carry := false;
  Overflow := false;
  if Count = 0 then
    exit(Value);
  if Count < &40 then
  begin
    if Count < Bits then
    begin
      Lost := Value shr (Bits - Count);
      Result := Value shl Count and Mask;
      Carry := odd(Lost);
      Width := Count;
    end
    else
    begin
      Lost := Value;
      Result := 0;
      Carry := (Count = Bits) and odd(Value);
      Width := Bits;
    end;
    AllSign := 0;
    if Result and Sign <> 0 then
      AllSign := int64(1) shl Width - 1;
    Overflow := Lost <> AllSign;
    exit;
  end;
  Count := &100 - Count;
  if Value and Sign <> 0 then
    Value := Value or not Mask;                { extend the sign }
  Carry := odd(SarInt64(Value, Count - 1));
  Result := SarInt64(Value, Count) and Mask;
end;

procedure Ash(C: TCpu);
var
  Reg, Count: longint;
  Value: int64;
  Carry, Overflow: boolean;
begin
  Reg := RegisterField(C);
  Count := SignedSource(C) and &77;
  Value := ArithmeticShift(C.State.R[Reg], 16, Count, Carry, Overflow);
  C.State.R[Reg] := Value;
  SetCodes(C, Value and &100000 <> 0, Value = 0, Overflow, Carry);
end;

{ With an odd register both halves are the same one, so a right shift rotates it. }
procedure Ashc(C: TCpu);
var
  Reg, Count: longint;
  Value: int64;
  Carry, Overflow: boolean;
begin
  Reg := RegisterField(C);
  Count := SignedSource(C) and &77;
  Value := ArithmeticShift(int64(C.State.R[Reg]) shl 16 or C.State.R[Reg or 1], 32, Count,
    Carry, Overflow);
  C.State.R[Reg] := Value shr 16;
  C.State.R[Reg or 1] := Value and &177777;
  SetCodes(C, Value and $80000000 <> 0, Value = 0, Overflow, Carry);
end;

procedure Xor_(C: TCpu);
var
  Spec, Address, Source, Value: longint;
begin
  Spec := C.Op and &77;
  Source := C.State.R[RegisterField(C)];
  Address := C.OperandAddress(Spec, false);
  if C.Profile.LateRegisterSource then
    Source := C.State.R[RegisterField(C)];
  Value := C.ReadForUpdate(Spec, Address, false) xor Source;
  SetCodes(C, Value and &100000 <> 0, Value = 0, false, C.State.Psw and PSW_C <> 0);
  C.WriteUpdated(Spec, Address, Value, false);
end;

procedure Sob(C: TCpu);
var
  Reg, Value: longint;
begin
  Reg := RegisterField(C);
  Value := (C.State.R[Reg] - 1) and &177777;
  C.State.R[Reg] := Value;
  if Value <> 0 then
    C.State.R[PC] := (C.State.R[PC] - 2 * (C.Op and &77)) and &177777;
end;

{ The N flag into every bit of the destination }
procedure Sxt(C: TCpu);
var
  Spec, Address, Value: longint;
begin
  Spec := C.Op and &77;
  Address := C.OperandAddress(Spec, false);
  Value := 0;
  if C.State.Psw and PSW_N <> 0 then
    Value := &177777;
  C.State.Psw := (C.State.Psw and not (PSW_Z or PSW_V)) or ord(Value = 0) shl 2;
  C.WriteOperand(Spec, Address, Value, false);
end;

{ FADD, FSUB, FMUL, FDIV: register r points to two F numbers, the source at (r) and
  the accumulator at 4(r). The result replaces the accumulator and r advances by 4.
  Overflow, underflow and division by zero leave both alone and trap through 244. }
procedure Fis(C: TCpu);
var
  Reg, Base, i, Overflow: longint;
  ISpace: boolean;
  Numbers: array[0..1] of qword;       { source, accumulator }
  Value: qword;
  Fp: TFloatUnit;
begin
  if not C.Profile.HasFis then
  begin
    C.RequestTrap(TRAP_ILL);
    exit;
  end;
  Reg := C.Op and 7;
  ISpace := Reg = PC;
  Base := C.State.R[Reg];
  if C.Op and &740 <> 0 then             { not defined, but the 11/03 still reads (r) }
  begin
    C.Board.ReadWord(Base, ISpace);
    C.RequestTrap(TRAP_ILL);
    exit;
  end;
  for i := 0 to 1 do
  begin
    Numbers[i] := qword(C.Board.ReadWord((Base + 4 * i) and &177777, ISpace)) shl 48;
    Numbers[i] := Numbers[i]
      or qword(C.Board.ReadWord((Base + 4 * i + 2) and &177777, ISpace)) shl 32;
    if (Numbers[i] shr 55) = &400 then
      Numbers[i] := 0;                   { -0 counts as 0 }
  end;
  Fp := C.State.Fp;
  Fp.Fec := 0;
  Fp.Fps := FPS_IU or FPS_IV;            { overflow and underflow always trap }
  Fp.InstructionPc := C.OpAddress;
  SetCodes(C, false, false, false, false);
  case C.Op shr 3 and 3 of
    0: Value := Fp.Add(Numbers[1], Numbers[0], Overflow);
    1: Value := Fp.Subtract(Numbers[1], Numbers[0], Overflow);
    2: Value := Fp.Multiply(Numbers[1], Numbers[0], Overflow);
  else
    if Numbers[0] = 0 then
    begin
      SetCodes(C, true, false, true, true);
      C.RequestTrap(TRAP_FPE);
      exit;
    end;
    Value := Fp.Divide(Numbers[1], Numbers[0], Overflow);
  end;
  if Fp.Fec <> 0 then
  begin
    SetCodes(C, Fp.Fec = FEC_UNFLO, false, true, false);
    exit;                                { the floating-point unit has asked for the trap }
  end;
  C.Board.WriteWord((Base + 4) and &177777, Value shr 48, ISpace);
  C.Board.WriteWord((Base + 6) and &177777, Value shr 32 and &177777, ISpace);
  C.State.R[Reg] := (Base + 4) and &177777;
  SetCodes(C, Value shr 63 <> 0, Value shr 32 = 0, false, false);
end;

procedure DefineEisInstructions(C: TCpu);
begin
  C.Define(&070000, &177000, capEis, @Mul);
  C.Define(&071000, &177000, capEis, @Div_);
  C.Define(&072000, &177000, capEis, @Ash);
  C.Define(&073000, &177000, capEis, @Ashc);
  C.Define(&074000, &177000, capEis, @Xor_);
  C.Define(&075000, &177000, capEis, @Fis);
  C.Define(&077000, &177000, capEis, @Sob);
  C.Define(&006700, &177700, capEis, @Sxt);
end;

end.
