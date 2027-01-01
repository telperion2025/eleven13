{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ The FP11 instructions, 170000-177777. IR<11:8> selects the operation, IR<7:6> an
  accumulator AC0-AC3, IR<5:0> the other operand:

      1700dd  CFCC 170000, SETF 170001, SETI 170002, SETD 170011, SETL 170012
      1701ss  LDFPS    1702dd  STFPS    1703dd  STST
      1704dd  CLRf     1705dd  TSTf     1706dd  ABSf     1707dd  NEGf
      171(0+ac)ss  MULf     171(4+ac)ss  MODf
      172(0+ac)ss  ADDf     172(4+ac)ss  LDf
      173(0+ac)ss  SUBf     173(4+ac)ss  CMPf
      174(0+ac)dd  STf      174(4+ac)ss  DIVf
      175(0+ac)dd  STEXP    175(4+ac)dd  STCfi
      176(0+ac)dd  STCff'   176(4+ac)ss  LDEXP
      177(0+ac)ss  LDCif    177(4+ac)ss  LDCff'

  Mode 0 names an accumulator AC0-AC5 for a floating operand (AC6 and AC7 are
  illegal) and a general register for an integer operand. (Rn)+ and -(Rn) step by
  the operand's length: 4 bytes for F, 8 for D, 2 or 4 for an integer. An immediate
  is always one word, the most significant one.

  An illegal operand, division by zero and an enabled undefined variable stop the
  instruction before it changes anything: Stop.

  Counterpart of pdp11/cpu/instructions/fp11.py. }
unit CpuFloat;

{$mode objfpc}{$H+}

interface

uses Cpu;

procedure DefineFloatInstructions(C: TCpu);

implementation

uses Profiles, Bus, CpuState, FloatArith;

const
  IMMEDIATE = &27;

{ An FP exception ends the instruction. The trap, if any, has been requested. }
procedure Stop;
begin
  raise EBusAbort.Create(0, 0);
end;

{ Address of a memory operand of Length bytes }
function LongAddress(C: TCpu; Spec, Length: longint): longint;
var
  Reg: longint;
begin
  Reg := Spec and 7;
  if (Reg = PC) or not (Spec shr 3 in [2, 4]) then
    exit(C.OperandAddress(Spec, false));
  if Spec shr 3 = 2 then
  begin
    Result := C.State.R[Reg];
    C.State.R[Reg] := (Result + Length) and &177777;
    C.State.NoteRegisterChange(Reg, Length);
  end
  else
  begin
    Result := (C.State.R[Reg] - Length) and &177777;
    C.State.R[Reg] := Result;
    C.State.NoteRegisterChange(Reg, -Length);
    if Reg = SP then
      C.CheckStack(Result);
  end;
end;

{ Read an operand of Count words, most significant first. }
function ReadWords(C: TCpu; Spec, Address, Count: longint): qword;
var
  i: longint;
begin
  Result := 0;
  for i := 0 to Count - 1 do
  begin
    Result := Result shl 16;
    if (i = 0) or (Spec <> IMMEDIATE) then
      Result := Result or qword(C.Board.ReadWord((Address + 2 * i) and &177777, InIStream(Spec)));
  end;
end;

procedure WriteWords(C: TCpu; Spec, Address, Count: longint; Value: qword);
var
  i: longint;
begin
  for i := 0 to Count - 1 do
    if (i = 0) or (Spec <> IMMEDIATE) then
      C.Board.WriteWord((Address + 2 * i) and &177777,
        Value shr (16 * (Count - 1 - i)) and &177777, InIStream(Spec));
end;

{ Where a floating operand is: an accumulator number or an address }
function FloatAddress(C: TCpu; Spec: longint; IsDouble: boolean): longint;
begin
  if Spec >= &10 then
    exit(LongAddress(C, Spec, 4 + 4 * ord(IsDouble)));
  if Spec >= 6 then
  begin
    C.State.Fp.RaiseException(FEC_OP);
    Stop;
  end;
  Result := Spec;
end;

function ReadFloat(C: TCpu; Spec, Address: longint; IsDouble: boolean): qword;
begin
  if Spec < &10 then
    exit(C.State.Fp.Load(Address, IsDouble));
  if IsDouble then
    Result := ReadWords(C, Spec, Address, 4)
  else
    Result := ReadWords(C, Spec, Address, 2) shl 32;
  if (Result and FP_SIGN <> 0) and (FpExponent(Result) = 0)
    and C.State.Fp.RaiseException(FEC_UNDFV) then
    Stop;
end;

procedure WriteFloat(C: TCpu; Spec, Address: longint; IsDouble: boolean; Number: qword);
begin
  if Spec < &10 then
    C.State.Fp.Store(Address, Number, IsDouble)
  else if IsDouble then
    WriteWords(C, Spec, Address, 4, Number)
  else
    WriteWords(C, Spec, Address, 2, Number shr 32);
end;

{ A number with exponent 0 is zero whatever its other bits say. }
function Clean(Number: qword): qword; inline;
begin
  if FpExponent(Number) = 0 then
    Result := 0
  else
    Result := Number;
end;

{ -- decoding helpers }

function IsDoubleMode(C: TCpu): boolean; inline;
begin
  Result := C.State.Fp.Fps and FPS_D <> 0;
end;

function Accumulator(C: TCpu): longint; inline;
begin
  Result := C.Op shr 6 and 3;
end;

{ The floating operand in IR<5:0>, in the current precision }
function FloatSource(C: TCpu): qword;
var
  Spec: longint;
  IsDouble: boolean;
begin
  Spec := C.Op and &77;
  IsDouble := IsDoubleMode(C);
  Result := ReadFloat(C, Spec, FloatAddress(C, Spec, IsDouble), IsDouble);
end;

{ Condition codes in both the PSW and the FPS }
procedure SetBothCodes(C: TCpu; Codes: longint);
begin
  C.State.Psw := (C.State.Psw and not PSW_CC) or Codes;
  C.State.Fp.Fps := (C.State.Fp.Fps and not FPS_CC) or Codes;
end;

procedure Finish(C: TCpu; Ac: longint; Number: qword; Overflow: longint);
begin
  C.State.Fp.Store(Ac, Number, IsDoubleMode(C));
  C.State.Fp.SetCc(Number, Overflow);
end;

{ -- instructions ----------------------------------------------------------------- }

procedure Special(C: TCpu);
var
  Fp: TFloatUnit;
begin
  Fp := C.State.Fp;
  case C.Op of
    &170000: C.State.Psw := (C.State.Psw and not PSW_CC) or (Fp.Fps and FPS_CC);
    &170001: Fp.Fps := Fp.Fps and not FPS_D;
    &170002: Fp.Fps := Fp.Fps and not FPS_L;
    &170011: Fp.Fps := Fp.Fps or FPS_D;
    &170012: Fp.Fps := Fp.Fps or FPS_L;
  else
    Fp.RaiseException(FEC_OP);
  end;
end;

procedure Ldfps(C: TCpu);
var
  Spec: longint;
begin
  Spec := C.Op and &77;
  C.State.Fp.Fps := C.ReadOperand(Spec, C.OperandAddress(Spec, false), false) and FPS_RW;
end;

procedure Stfps(C: TCpu);
var
  Spec: longint;
begin
  Spec := C.Op and &77;
  C.WriteOperand(Spec, C.OperandAddress(Spec, false), C.State.Fp.Fps, false);
end;

procedure Stst(C: TCpu);
var
  Spec: longint;
  Fp: TFloatUnit;
begin
  Spec := C.Op and &77;
  Fp := C.State.Fp;
  if Spec < &10 then
    C.State.R[Spec] := Fp.Fec
  else
    WriteWords(C, Spec, LongAddress(C, Spec, 4), 2, Fp.Fec shl 16 or Fp.Fea);
end;

{ CLRf, TSTf, ABSf, NEGf }
procedure SingleOperand(C: TCpu);
var
  Spec, Address: longint;
  IsDouble: boolean;
  Number: qword;
begin
  Spec := C.Op and &77;
  IsDouble := IsDoubleMode(C);
  Address := FloatAddress(C, Spec, IsDouble);
  Number := 0;
  if Accumulator(C) <> 0 then
    Number := ReadFloat(C, Spec, Address, IsDouble);
  if Accumulator(C) = 1 then
  begin
    C.State.Fp.SetCc(Number);
    exit;
  end;
  Number := Clean(Number);
  if Number <> 0 then
    if Accumulator(C) = 2 then
      Number := Number and not FP_SIGN
    else
      Number := Number xor FP_SIGN;
  WriteFloat(C, Spec, Address, IsDouble, Number);
  C.State.Fp.SetCc(Number);
end;

procedure Addf(C: TCpu);
var
  Number: qword;
  Overflow: longint;
begin
  Number := FloatSource(C);
  Number := C.State.Fp.Add(C.State.Fp.Load(Accumulator(C), IsDoubleMode(C)), Number, Overflow);
  Finish(C, Accumulator(C), Number, Overflow);
end;

procedure Subf(C: TCpu);
var
  Number: qword;
  Overflow: longint;
begin
  Number := FloatSource(C);
  Number := C.State.Fp.Subtract(C.State.Fp.Load(Accumulator(C), IsDoubleMode(C)), Number, Overflow);
  Finish(C, Accumulator(C), Number, Overflow);
end;

procedure Mulf(C: TCpu);
var
  Number: qword;
  Overflow: longint;
begin
  Number := FloatSource(C);
  Number := C.State.Fp.Multiply(C.State.Fp.Load(Accumulator(C), IsDoubleMode(C)), Number, Overflow);
  Finish(C, Accumulator(C), Number, Overflow);
end;

procedure Divf(C: TCpu);
var
  Number: qword;
  Overflow: longint;
begin
  Number := FloatSource(C);
  if FpExponent(Number) = 0 then
  begin
    C.State.Fp.RaiseException(FEC_DZRO);
    Stop;
  end;
  Number := C.State.Fp.Divide(C.State.Fp.Load(Accumulator(C), IsDoubleMode(C)), Number, Overflow);
  Finish(C, Accumulator(C), Number, Overflow);
end;

{ AC <- fraction part of the product, AC or 1 <- integer part }
procedure Modf(C: TCpu);
var
  Number, IntegerPart, FractionPart: qword;
  Overflow: longint;
begin
  Number := FloatSource(C);
  C.State.Fp.MultiplySplit(C.State.Fp.Load(Accumulator(C), IsDoubleMode(C)), Number,
    IntegerPart, FractionPart, Overflow);
  C.State.Fp.Store(Accumulator(C) or 1, IntegerPart, IsDoubleMode(C));
  Finish(C, Accumulator(C), FractionPart, Overflow);
end;

procedure Ldf(C: TCpu);
begin
  Finish(C, Accumulator(C), FloatSource(C), 0);
end;

{ STf leaves the condition codes alone. }
procedure Stf(C: TCpu);
var
  Spec: longint;
  IsDouble: boolean;
begin
  Spec := C.Op and &77;
  IsDouble := IsDoubleMode(C);
  WriteFloat(C, Spec, FloatAddress(C, Spec, IsDouble), IsDouble,
    C.State.Fp.Load(Accumulator(C), IsDouble));
end;

{ Condition codes of source - AC. Two zeros clear the AC. }
procedure Cmpf(C: TCpu);
var
  Source, Number: qword;
  Fp: TFloatUnit;
begin
  Fp := C.State.Fp;
  Source := Clean(FloatSource(C));
  Number := Clean(Fp.Load(Accumulator(C), IsDoubleMode(C)));
  Fp.Fps := (Fp.Fps and not FPS_CC) or Fp.CompareCc(Source, Number);
  if (Source = 0) and (Number = 0) then
    Fp.Store(Accumulator(C), 0, IsDoubleMode(C));
end;

{ Store the unbiased exponent. }
procedure Stexp(C: TCpu);
var
  Spec, Exp: longint;
begin
  Spec := C.Op and &77;
  Exp := (FpExponent(C.State.Fp.Ac[Accumulator(C)]) - FP_BIAS) and &177777;
  SetBothCodes(C, Exp shr 12 and FPS_N or ord(Exp = 0) shl 2);
  C.WriteOperand(Spec, C.OperandAddress(Spec, false), Exp, false);
end;

{ Replace the exponent of AC. }
procedure Ldexp(C: TCpu);
var
  Spec, Exp, Overflow: longint;
  Number: qword;
  Fp: TFloatUnit;
begin
  Fp := C.State.Fp;
  Spec := C.Op and &77;
  Exp := smallint(C.ReadOperand(Spec, C.OperandAddress(Spec, false), false));
  Number := Fp.Load(Accumulator(C), IsDoubleMode(C)) and not (qword(&377) shl 55);
  Number := Number or qword((Exp + FP_BIAS) and &377) shl 55;
  Overflow := 0;
  if Exp > &177 then
  begin
    Overflow := FPS_V;
    if not Fp.RaiseException(FEC_OVFLO) then
      Number := 0;
  end
  else if (Exp <= -&200) and not Fp.RaiseException(FEC_UNFLO) then
    Number := 0;
  Finish(C, Accumulator(C), Number, Overflow);
end;

{ Load an integer. A register supplies the high word of a long. }
procedure Ldcif(C: TCpu);
var
  Spec: longint;
  IsLong: boolean;
  Value: longword;
begin
  Spec := C.Op and &77;
  IsLong := C.State.Fp.Fps and FPS_L <> 0;
  if Spec < &10 then
    Value := longword(C.State.R[Spec]) shl 16
  else if IsLong then
    Value := ReadWords(C, Spec, LongAddress(C, Spec, 4), 2)
  else
    Value := ReadWords(C, Spec, LongAddress(C, Spec, 2), 1) shl 16;
  Finish(C, Accumulator(C), C.State.Fp.FromInteger(Value, IsLong), 0);
end;

{ Store as an integer; C when it does not fit. }
procedure Stcfi(C: TCpu);
var
  Spec, Codes: longint;
  IsLong, Fits: boolean;
  Value: longword;
  Fp: TFloatUnit;
begin
  Fp := C.State.Fp;
  Spec := C.Op and &77;
  IsLong := Fp.Fps and FPS_L <> 0;
  Value := Fp.ToInteger(Fp.Load(Accumulator(C), IsDoubleMode(C)), IsLong, Fits);
  Codes := longint(Value shr 28) and FPS_N or ord(Value = 0) shl 2;
  if not Fits then
  begin
    Codes := Codes or FPS_C;
    Fp.RaiseException(FEC_ICVT);
  end;
  SetBothCodes(C, Codes);
  if Spec < &10 then
    C.State.R[Spec] := Value shr 16
  else if IsLong then
    WriteWords(C, Spec, LongAddress(C, Spec, 4), 2, Value)
  else
    WriteWords(C, Spec, LongAddress(C, Spec, 2), 1, Value shr 16);
end;

{ Load a number of the other precision. }
procedure Ldcff(C: TCpu);
var
  Spec, Overflow: longint;
  IsDouble: boolean;
  Number: qword;
begin
  Spec := C.Op and &77;
  IsDouble := IsDoubleMode(C);
  Number := Clean(ReadFloat(C, Spec, FloatAddress(C, Spec, not IsDouble), not IsDouble));
  Overflow := 0;
  if C.State.Fp.Fps and (FPS_D or FPS_T) = 0 then
    Number := C.State.Fp.RoundToF(Number, Overflow);
  Finish(C, Accumulator(C), Number, Overflow);
end;

{ Store in the other precision. }
procedure Stcff(C: TCpu);
var
  Spec, Overflow: longint;
  IsDouble: boolean;
  Number: qword;
begin
  Spec := C.Op and &77;
  IsDouble := IsDoubleMode(C);
  Number := Clean(C.State.Fp.Load(Accumulator(C), IsDouble));
  Overflow := 0;
  if C.State.Fp.Fps and (FPS_D or FPS_T) = FPS_D then
    Number := C.State.Fp.RoundToF(Number, Overflow);
  WriteFloat(C, Spec, FloatAddress(C, Spec, not IsDouble), not IsDouble, Number);
  C.State.Fp.SetCc(Number, Overflow);
end;

const
  { By IR<11:8>. Operation 0 depends on IR<7:6> too. }
  Operations: array[1..15] of TInstruction = (
    @SingleOperand, @Mulf, @Modf, @Addf, @Ldf, @Subf, @Cmpf,
    @Stf, @Divf, @Stexp, @Stcfi, @Stcff, @Ldexp, @Ldcif, @Ldcff);

procedure FloatInstruction(C: TCpu);
begin
  C.State.Fp.InstructionPc := C.OpAddress;
  if C.Op and &7400 <> 0 then
    Operations[C.Op shr 8 and 15](C)
  else
    case Accumulator(C) of
      0: Special(C);
      1: Ldfps(C);
      2: Stfps(C);
      3: Stst(C);
    end;
end;

procedure DefineFloatInstructions(C: TCpu);
begin
  C.Define(&170000, &170000, capFpu, @FloatInstruction);
end;

end.
