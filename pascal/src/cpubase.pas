{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ The basic instruction set: everything on the 11/20, plus the small additions of
  the later machines (RTT, MFPT, SPL, MTPS, MFPS, MARK, MFPI, MTPI, MFPD, MTPD).

  Condition codes are set before the result is written, because the destination
  can be the PSW itself.

  Counterpart of pdp11/cpu/instructions/control.py, single_operand.py,
  double_operand.py, branch.py and jump_subroutine.py. }
unit CpuBase;

{$mode objfpc}{$H+}

interface

uses Cpu;

procedure DefineBaseInstructions(C: TCpu);

implementation

uses Profiles, Bus, CpuState;

{ N and Z for a result of 8 or 16 bits }
function NZ(Value: longint; IsByte: boolean): longint; inline;
begin
  if IsByte then
    Result := Value shr 4 and PSW_N
  else
    Result := Value shr 12 and PSW_N;
  if Value = 0 then
    Result := Result or PSW_Z;
end;

procedure SetCodes(C: TCpu; Changed, Codes: longint); inline;
begin
  C.State.Psw := (C.State.Psw and not Changed) or Codes;
end;

{ Codes with C, and V = N xor C, for the shifts and rotates }
function ShiftCodes(Codes, CarryBit: longint): longint; inline;
begin
  Result := Codes or CarryBit;
  if (Codes shr 3 and 1) <> CarryBit then
    Result := Result or PSW_V;
end;

{ N, Z, V and C of Minuend - Subtrahend }
function SubtractCodes(Minuend, Subtrahend: longint; IsByte: boolean): longint; inline;
var
  Difference: longint;
begin
  Difference := Minuend - Subtrahend;
  if IsByte then
  begin
    Result := NZ(Difference and &377, true);
    if ((Minuend xor Subtrahend) and (Minuend xor Difference)) and &200 <> 0 then
      Result := Result or PSW_V;
  end
  else
  begin
    Result := NZ(Difference and &177777, false);
    if ((Minuend xor Subtrahend) and (Minuend xor Difference)) and &100000 <> 0 then
      Result := Result or PSW_V;
  end;
  if Difference < 0 then
    Result := Result or PSW_C;
end;

{ -- double operand --------------------------------------------------------------- }

{ Read the source, then evaluate the destination address. The order shows in forms
  like ADD R1,(R1)+: most models use R1 as it was, but the 11/20 and J-11 read a
  source register only after the destination's autoincrement or autodecrement. }
procedure SourceThenDestination(C: TCpu; IsByte: boolean; out Source, Address: longint); inline;
var
  Spec: longint;
begin
  Spec := C.Op shr 6 and &77;
  if (Spec < &10) and C.Profile.LateRegisterSource then
  begin
    Address := C.OperandAddress(C.Op and &77, IsByte);
    Source := C.ReadOperand(Spec, -1, IsByte);
  end
  else
  begin
    Source := C.ReadOperand(Spec, C.OperandAddress(Spec, IsByte), IsByte);
    Address := C.OperandAddress(C.Op and &77, IsByte);
  end;
end;

procedure Mov(C: TCpu);
var
  Value, Address: longint;
begin
  SourceThenDestination(C, false, Value, Address);
  SetCodes(C, PSW_NZV, NZ(Value, false));
  C.WriteOperand(C.Op and &77, Address, Value, false);
end;

{ To a register, MOVB extends the sign. }
procedure Movb(C: TCpu);
var
  Value, Address: longint;
begin
  SourceThenDestination(C, true, Value, Address);
  SetCodes(C, PSW_NZV, NZ(Value, true));
  if Address < 0 then
    C.State.R[C.Op and 7] := shortint(Value) and &177777
  else
    C.WriteOperand(C.Op and &77, Address, Value, true);
end;

{ CMP is source - destination, the reverse of SUB. }
procedure Compare(C: TCpu; IsByte: boolean); inline;
var
  Source, Address, Destination: longint;
begin
  SourceThenDestination(C, IsByte, Source, Address);
  Destination := C.ReadOperand(C.Op and &77, Address, IsByte);
  SetCodes(C, PSW_CC, SubtractCodes(Source, Destination, IsByte));
end;

procedure Cmp(C: TCpu);
begin
  Compare(C, false);
end;

procedure Cmpb(C: TCpu);
begin
  Compare(C, true);
end;

procedure BitTest(C: TCpu; IsByte: boolean); inline;
var
  Source, Address: longint;
begin
  SourceThenDestination(C, IsByte, Source, Address);
  Source := Source and C.ReadOperand(C.Op and &77, Address, IsByte);
  SetCodes(C, PSW_NZV, NZ(Source, IsByte));
end;

procedure Bit(C: TCpu);
begin
  BitTest(C, false);
end;

procedure Bitb(C: TCpu);
begin
  BitTest(C, true);
end;

procedure BitClear(C: TCpu; IsByte: boolean); inline;
var
  Source, Address, Value: longint;
begin
  SourceThenDestination(C, IsByte, Source, Address);
  Value := C.ReadForUpdate(C.Op and &77, Address, IsByte) and not Source;
  SetCodes(C, PSW_NZV, NZ(Value, IsByte));
  C.WriteUpdated(C.Op and &77, Address, Value, IsByte);
end;

procedure Bic(C: TCpu);
begin
  BitClear(C, false);
end;

procedure Bicb(C: TCpu);
begin
  BitClear(C, true);
end;

procedure BitSet(C: TCpu; IsByte: boolean); inline;
var
  Source, Address, Value: longint;
begin
  SourceThenDestination(C, IsByte, Source, Address);
  Value := C.ReadForUpdate(C.Op and &77, Address, IsByte) or Source;
  SetCodes(C, PSW_NZV, NZ(Value, IsByte));
  C.WriteUpdated(C.Op and &77, Address, Value, IsByte);
end;

procedure Bis(C: TCpu);
begin
  BitSet(C, false);
end;

procedure Bisb(C: TCpu);
begin
  BitSet(C, true);
end;

procedure Add(C: TCpu);
var
  Source, Address, Destination, Sum, Codes: longint;
begin
  SourceThenDestination(C, false, Source, Address);
  Destination := C.ReadForUpdate(C.Op and &77, Address, false);
  Sum := Destination + Source;
  Codes := Sum shr 16;                       { C }
  if (not (Destination xor Source) and (Destination xor Sum)) and &100000 <> 0 then
    Codes := Codes or PSW_V;
  Sum := Sum and &177777;
  SetCodes(C, PSW_CC, Codes or NZ(Sum, false));
  C.WriteUpdated(C.Op and &77, Address, Sum, false);
end;

procedure Sub(C: TCpu);
var
  Source, Address, Destination: longint;
begin
  SourceThenDestination(C, false, Source, Address);
  Destination := C.ReadForUpdate(C.Op and &77, Address, false);
  SetCodes(C, PSW_CC, SubtractCodes(Destination, Source, false));
  C.WriteUpdated(C.Op and &77, Address, (Destination - Source) and &177777, false);
end;

{ -- single operand ---------------------------------------------------------------- }

procedure Clear(C: TCpu; IsByte: boolean); inline;
var
  Spec, Address: longint;
begin
  Spec := C.Op and &77;
  Address := C.OperandAddress(Spec, IsByte);
  SetCodes(C, PSW_CC, PSW_Z);
  C.WriteOperand(Spec, Address, 0, IsByte);
end;

procedure Clr(C: TCpu);
begin
  Clear(C, false);
end;

procedure Clrb(C: TCpu);
begin
  Clear(C, true);
end;

procedure Test(C: TCpu; IsByte: boolean); inline;
var
  Spec: longint;
begin
  Spec := C.Op and &77;
  SetCodes(C, PSW_CC, NZ(C.ReadOperand(Spec, C.OperandAddress(Spec, IsByte), IsByte), IsByte));
end;

procedure Tst(C: TCpu);
begin
  Test(C, false);
end;

procedure Tstb(C: TCpu);
begin
  Test(C, true);
end;

type
  { The instructions that replace their operand by a function of it }
  TUnaryOp = (uoCom, uoInc, uoDec, uoNeg, uoAdc, uoSbc, uoRor, uoRol, uoAsr, uoAsl);

procedure Unary(C: TCpu; Operation: TUnaryOp; IsByte: boolean); inline;
var
  Spec, Address, Old, Value, Codes, Changed, Mask, Sign, Carry: longint;
begin
  if IsByte then
    Sign := &200
  else
    Sign := &100000;
  Mask := 2 * Sign - 1;
  Spec := C.Op and &77;
  Address := C.OperandAddress(Spec, IsByte);
  Old := C.ReadForUpdate(Spec, Address, IsByte);
  Carry := C.State.Psw and PSW_C;
  Changed := PSW_CC;
  case Operation of
    uoCom:
      begin
        Value := Old xor Mask;
        Codes := NZ(Value, IsByte) or PSW_C;
      end;
    uoInc:
      begin
        Value := (Old + 1) and Mask;
        Codes := NZ(Value, IsByte);
        if Value = Sign then
          Codes := Codes or PSW_V;
        Changed := PSW_NZV;
      end;
    uoDec:
      begin
        Value := (Old - 1) and Mask;
        Codes := NZ(Value, IsByte);
        if Old = Sign then
          Codes := Codes or PSW_V;
        Changed := PSW_NZV;
      end;
    uoNeg:
      begin
        Value := -Old and Mask;
        Codes := NZ(Value, IsByte);
        if Old = Sign then
          Codes := Codes or PSW_V;
        if Old <> 0 then
          Codes := Codes or PSW_C;
      end;
    uoAdc:
      begin
        Value := (Old + Carry) and Mask;
        Codes := NZ(Value, IsByte);
        if (Carry <> 0) and (Value = Sign) then
          Codes := Codes or PSW_V;
        if (Carry <> 0) and (Value = 0) then
          Codes := Codes or PSW_C;
      end;
    uoSbc:
      begin
        Value := (Old - Carry) and Mask;
        Codes := NZ(Value, IsByte);
        if (Carry <> 0) and (Old = Sign) then
          Codes := Codes or PSW_V;
        if (Carry <> 0) and (Old = 0) then
          Codes := Codes or PSW_C;
      end;
    uoRor:
      begin
        Value := Old shr 1 or Carry * Sign;
        Codes := ShiftCodes(NZ(Value, IsByte), Old and 1);
      end;
    uoRol:
      begin
        Value := (Old shl 1 or Carry) and Mask;
        Codes := ShiftCodes(NZ(Value, IsByte), ord(Old and Sign <> 0));
      end;
    uoAsr:
      begin
        Value := Old shr 1 or Old and Sign;
        Codes := ShiftCodes(NZ(Value, IsByte), Old and 1);
      end;
    uoAsl:
      begin
        Value := Old shl 1 and Mask;
        Codes := ShiftCodes(NZ(Value, IsByte), ord(Old and Sign <> 0));
      end;
  end;
  SetCodes(C, Changed, Codes);
  C.WriteUpdated(Spec, Address, Value, IsByte);
end;

procedure Com(C: TCpu);  begin Unary(C, uoCom, false); end;
procedure Comb(C: TCpu); begin Unary(C, uoCom, true); end;
procedure Inc_(C: TCpu); begin Unary(C, uoInc, false); end;
procedure Incb(C: TCpu); begin Unary(C, uoInc, true); end;
procedure Dec_(C: TCpu); begin Unary(C, uoDec, false); end;
procedure Decb(C: TCpu); begin Unary(C, uoDec, true); end;
procedure Neg(C: TCpu);  begin Unary(C, uoNeg, false); end;
procedure Negb(C: TCpu); begin Unary(C, uoNeg, true); end;
procedure Adc(C: TCpu);  begin Unary(C, uoAdc, false); end;
procedure Adcb(C: TCpu); begin Unary(C, uoAdc, true); end;
procedure Sbc(C: TCpu);  begin Unary(C, uoSbc, false); end;
procedure Sbcb(C: TCpu); begin Unary(C, uoSbc, true); end;
procedure Ror(C: TCpu);  begin Unary(C, uoRor, false); end;
procedure Rorb(C: TCpu); begin Unary(C, uoRor, true); end;
procedure Rol(C: TCpu);  begin Unary(C, uoRol, false); end;
procedure Rolb(C: TCpu); begin Unary(C, uoRol, true); end;
procedure Asr(C: TCpu);  begin Unary(C, uoAsr, false); end;
procedure Asrb(C: TCpu); begin Unary(C, uoAsr, true); end;
procedure Asl(C: TCpu);  begin Unary(C, uoAsl, false); end;
procedure Aslb(C: TCpu); begin Unary(C, uoAsl, true); end;

{ N and Z come from the new low byte. The 11/20 leaves V alone. }
procedure Swab(C: TCpu);
var
  Spec, Address, Value, Changed: longint;
begin
  Spec := C.Op and &77;
  Address := C.OperandAddress(Spec, false);
  Value := C.ReadForUpdate(Spec, Address, false);
  Value := (Value shl 8 or Value shr 8) and &177777;
  Changed := PSW_CC;
  if not C.Profile.SwabClearsV then
    Changed := PSW_N or PSW_Z or PSW_C;
  SetCodes(C, Changed, NZ(Value and &377, true));
  C.WriteUpdated(Spec, Address, Value, false);
end;

{ -- branches: a signed offset in words from the PC after the branch ------------------ }

procedure Branch(C: TCpu); inline;
begin
  C.State.R[PC] := (C.State.R[PC] + 2 * shortint(C.Op and &377)) and &177777;
end;

{ N <> V }
function IsLess(Psw: longint): boolean; inline;
begin
  Result := (Psw shr 2 xor Psw) and PSW_V <> 0;
end;

procedure Br(C: TCpu);
begin
  Branch(C);
end;

procedure Bne(C: TCpu);
begin
  if C.State.Psw and PSW_Z = 0 then
    Branch(C);
end;

procedure Beq(C: TCpu);
begin
  if C.State.Psw and PSW_Z <> 0 then
    Branch(C);
end;

procedure Bge(C: TCpu);
begin
  if not IsLess(C.State.Psw) then
    Branch(C);
end;

procedure Blt(C: TCpu);
begin
  if IsLess(C.State.Psw) then
    Branch(C);
end;

procedure Bgt(C: TCpu);
begin
  if (C.State.Psw and PSW_Z = 0) and not IsLess(C.State.Psw) then
    Branch(C);
end;

procedure Ble(C: TCpu);
begin
  if (C.State.Psw and PSW_Z <> 0) or IsLess(C.State.Psw) then
    Branch(C);
end;

procedure Bpl(C: TCpu);
begin
  if C.State.Psw and PSW_N = 0 then
    Branch(C);
end;

procedure Bmi(C: TCpu);
begin
  if C.State.Psw and PSW_N <> 0 then
    Branch(C);
end;

procedure Bhi(C: TCpu);
begin
  if C.State.Psw and (PSW_C or PSW_Z) = 0 then
    Branch(C);
end;

procedure Blos(C: TCpu);
begin
  if C.State.Psw and (PSW_C or PSW_Z) <> 0 then
    Branch(C);
end;

procedure Bvc(C: TCpu);
begin
  if C.State.Psw and PSW_V = 0 then
    Branch(C);
end;

procedure Bvs(C: TCpu);
begin
  if C.State.Psw and PSW_V <> 0 then
    Branch(C);
end;

procedure Bcc(C: TCpu);
begin
  if C.State.Psw and PSW_C = 0 then
    Branch(C);
end;

procedure Bcs(C: TCpu);
begin
  if C.State.Psw and PSW_C <> 0 then
    Branch(C);
end;

{ -- jumps ------------------------------------------------------------------------------ }

{ Where JMP or JSR goes. A register has no address: that traps. }
function JumpTarget(C: TCpu; out Target: longint): boolean;
var
  Spec: longint;
begin
  Spec := C.Op and &77;
  Result := Spec >= &10;
  if not Result then
  begin
    if C.Profile.RegisterJumpVector = &4 then
      C.RequestTrap(TRAP_PRV)
    else
      C.RequestTrap(TRAP_ILL);
    exit;
  end;
  Target := C.OperandAddress(Spec, false);
  if C.Profile.JumpUsesIncremented and (Spec shr 3 = 2) then
    Target := C.State.R[Spec and 7];
end;

procedure Jmp(C: TCpu);
var
  Target: longint;
begin
  if JumpTarget(C, Target) then
    C.State.R[PC] := Target;
end;

procedure Jsr(C: TCpu);
var
  Target, Link: longint;
begin
  if not JumpTarget(C, Target) then
    exit;
  Link := C.Op shr 6 and 7;
  C.PushWord(C.State.R[Link]);
  C.State.R[Link] := C.State.R[PC];
  C.State.R[PC] := Target;
end;

procedure Rts(C: TCpu);
var
  Link: longint;
begin
  Link := C.Op and 7;
  C.State.R[PC] := C.State.R[Link];
  C.State.R[Link] := C.PopWord;
end;

{ SP <- PC + 2n, PC <- R5, R5 <- (SP)+ }
procedure Mark(C: TCpu);
var
  Frame: longint;
begin
  Frame := (C.State.R[PC] + 2 * (C.Op and &77)) and &177777;
  C.State.R[PC] := C.State.R[5];
  C.State.R[5] := C.Board.ReadWord(Frame);
  C.State.R[SP] := (Frame + 2) and &177777;
end;

{ -- traps ------------------------------------------------------------------------------- }

procedure Emt(C: TCpu);
begin
  C.RequestTrap(TRAP_EMT);
end;

procedure Trap(C: TCpu);
begin
  C.RequestTrap(TRAP_TRAP);
end;

procedure Bpt(C: TCpu);
begin
  C.RequestTrap(TRAP_BPT);
end;

procedure Iot(C: TCpu);
begin
  C.RequestTrap(TRAP_IOT);
end;

procedure Rtt(C: TCpu);
var
  StackPointer, NewPc, NewPsw: longint;
begin
  StackPointer := C.State.R[SP];
  NewPc := C.Board.ReadWord(StackPointer);
  NewPsw := C.Board.ReadWord((StackPointer + 2) and &177777);
  C.State.R[SP] := (StackPointer + 4) and &177777;
  if C.State.Mode <> MODE_KERNEL then
    C.State.LoadPswProtected(NewPsw)
  else
    C.State.LoadPsw(NewPsw);
  C.State.R[PC] := NewPc;
end;

{ A T bit that RTI restores traces at once; after RTT, and on the 11/20, it waits
  for the next instruction. }
procedure Rti(C: TCpu);
begin
  Rtt(C);
  if C.Profile.HasRtt and (C.State.Psw and PSW_T <> 0) then
    C.RequestTrap(TRAP_TRC);
end;

{ -- processor control ---------------------------------------------------------------------- }

procedure Halt_(C: TCpu);
begin
  if C.State.Mode = MODE_KERNEL then
    C.State.Halted := true
  else
  begin
    C.State.CpuError := C.State.CpuError or CPUERR_HALT;
    C.RequestTrap(TRAP_PRV);
  end;
end;

procedure Wait(C: TCpu);
begin
  C.State.Waiting := true;
end;

{ Bus init: every device drops what it is doing. A no-op outside kernel mode. }
procedure Reset_(C: TCpu);
var
  i: integer;
  Device: TBusDevice;
begin
  if C.State.Mode <> MODE_KERNEL then
    exit;
  C.Board.ResetCpuRegisters;
  for i := 0 to C.Board.Backplane.Count - 1 do
  begin
    Device := C.Board.Backplane[i];
    C.Clock.CancelOwnedBy(Device);
    Device.ClearAcknowledged;
    Device.Reset;
  end;
  C.Board.Backplane.Changed := true;
end;

{ R0 <- processor type. Reserved on older CPUs. }
procedure Mfpt(C: TCpu);
begin
  if C.Profile.CpuType = 0 then
    C.RequestTrap(TRAP_ILL)
  else
    C.State.R[0] := C.Profile.CpuType;
end;

{ 240-277: bits <3:0> select condition codes, bit 4 is set or clear }
procedure ConditionCodes(C: TCpu);
begin
  if C.Op and &20 <> 0 then
    C.State.Psw := C.State.Psw or (C.Op and &17)
  else
    C.State.Psw := C.State.Psw and not (C.Op and &17);
end;

procedure Spl(C: TCpu);
begin
  if C.State.Mode = MODE_KERNEL then
    SetCodes(C, PSW_IPL, (C.Op and 7) shl 5);
end;

{ The T bit cannot be changed this way, and outside kernel mode only the condition
  codes are written. }
procedure Mtps(C: TCpu);
var
  Spec, Value, Writable: longint;
begin
  Spec := C.Op and &77;
  Value := C.ReadOperand(Spec, C.OperandAddress(Spec, true), true);
  Writable := &357;
  if C.State.Mode <> MODE_KERNEL then
    Writable := &17;
  SetCodes(C, Writable, Value and Writable);
end;

{ To a register, MFPS extends the sign. }
procedure Mfps(C: TCpu);
var
  Spec, Address, Value: longint;
begin
  Spec := C.Op and &77;
  Address := C.OperandAddress(Spec, true);
  Value := C.State.Psw and &377;
  SetCodes(C, PSW_NZV, NZ(Value, true));
  if Address < 0 then
    C.State.R[Spec] := shortint(Value) and &177777
  else
    C.WriteOperand(Spec, Address, Value, true);
end;

{ -- moves between the current and the previous address space ------------------------------------ }

function PreviousMode(C: TCpu): longint; inline;
begin
  Result := C.State.Psw shr 12 and 3;
end;

procedure MoveFromPrevious(C: TCpu; ISpace: boolean);
var
  Spec, Address, Previous, Value: longint;
begin
  Spec := C.Op and &77;
  Previous := PreviousMode(C);
  Address := C.OperandAddress(Spec, false);
  if Address >= 0 then
  begin
    { When both modes are user, MFPI reads D space: a program cannot read the text
      of an execute-only page. }
    if (Previous = MODE_USER) and (C.State.Mode = MODE_USER) then
      ISpace := false;
    Value := C.Board.ReadWordMode(Address, Previous, ISpace);
  end
  else if (Spec = SP) and (Previous <> C.State.Mode) then
    Value := C.State.Sps[Previous]
  else
    Value := C.State.R[Spec];
  SetCodes(C, PSW_NZV, NZ(Value, false));
  C.PushWord(Value);
end;

{ The pop happens before the destination address is evaluated. }
procedure MoveToPrevious(C: TCpu; ISpace: boolean);
var
  Spec, Address, Previous, Value: longint;
begin
  Spec := C.Op and &77;
  Previous := PreviousMode(C);
  Value := C.PopWord;
  C.State.RegisterChanges := &26;               { MMR1: SP + 2 }
  SetCodes(C, PSW_NZV, NZ(Value, false));
  Address := C.OperandAddress(Spec, false);
  if Address >= 0 then
    C.Board.WriteWordMode(Address, Value, Previous, ISpace)
  else if (Spec = SP) and (Previous <> C.State.Mode) then
    C.State.Sps[Previous] := Value
  else
    C.State.R[Spec] := Value;
end;

procedure Mfpi(C: TCpu);
begin
  MoveFromPrevious(C, true);
end;

procedure Mfpd(C: TCpu);
begin
  MoveFromPrevious(C, false);
end;

procedure Mtpi(C: TCpu);
begin
  MoveToPrevious(C, true);
end;

procedure Mtpd(C: TCpu);
begin
  MoveToPrevious(C, false);
end;

{ -- opcodes ---------------------------------------------------------------------------------------- }

procedure DefineBaseInstructions(C: TCpu);

  { The word form, and the byte form with bit 15 set }
  procedure Pair(Pattern, Mask: longint; WordForm, ByteForm: TInstruction);
  begin
    C.Define(Pattern, Mask, capBase, WordForm);
    C.Define(&100000 or Pattern, Mask, capBase, ByteForm);
  end;

  procedure DefineBranch(Pattern: longint; Handler: TInstruction);
  begin
    C.Define(Pattern, &177400, capBase, Handler);
  end;

begin
  Pair(&010000, &170000, @Mov, @Movb);
  Pair(&020000, &170000, @Cmp, @Cmpb);
  Pair(&030000, &170000, @Bit, @Bitb);
  Pair(&040000, &170000, @Bic, @Bicb);
  Pair(&050000, &170000, @Bis, @Bisb);
  C.Define(&060000, &170000, capBase, @Add);
  C.Define(&160000, &170000, capBase, @Sub);

  Pair(&005000, &177700, @Clr, @Clrb);
  Pair(&005100, &177700, @Com, @Comb);
  Pair(&005200, &177700, @Inc_, @Incb);
  Pair(&005300, &177700, @Dec_, @Decb);
  Pair(&005400, &177700, @Neg, @Negb);
  Pair(&005500, &177700, @Adc, @Adcb);
  Pair(&005600, &177700, @Sbc, @Sbcb);
  Pair(&005700, &177700, @Tst, @Tstb);
  Pair(&006000, &177700, @Ror, @Rorb);
  Pair(&006100, &177700, @Rol, @Rolb);
  Pair(&006200, &177700, @Asr, @Asrb);
  Pair(&006300, &177700, @Asl, @Aslb);
  C.Define(&000300, &177700, capBase, @Swab);

  DefineBranch(&000400, @Br);
  DefineBranch(&001000, @Bne);
  DefineBranch(&001400, @Beq);
  DefineBranch(&002000, @Bge);
  DefineBranch(&002400, @Blt);
  DefineBranch(&003000, @Bgt);
  DefineBranch(&003400, @Ble);
  DefineBranch(&100000, @Bpl);
  DefineBranch(&100400, @Bmi);
  DefineBranch(&101000, @Bhi);
  DefineBranch(&101400, @Blos);
  DefineBranch(&102000, @Bvc);
  DefineBranch(&102400, @Bvs);
  DefineBranch(&103000, @Bcc);
  DefineBranch(&103400, @Bcs);

  C.Define(&000100, &177700, capBase, @Jmp);
  C.Define(&004000, &177000, capBase, @Jsr);
  C.Define(&000200, &177770, capBase, @Rts);
  C.Define(&006400, &177700, capEis, @Mark);
  C.Define(&104000, &177400, capBase, @Emt);
  C.Define(&104400, &177400, capBase, @Trap);

  C.Define(&000000, &177777, capBase, @Halt_);
  C.Define(&000001, &177777, capBase, @Wait);
  C.Define(&000002, &177777, capBase, @Rti);
  C.Define(&000003, &177777, capBase, @Bpt);
  C.Define(&000004, &177777, capBase, @Iot);
  C.Define(&000005, &177777, capBase, @Reset_);
  C.Define(&000006, &177777, capEis, @Rtt);
  C.Define(&000007, &177777, capBase, @Mfpt);
  C.Define(&000240, &177740, capBase, @ConditionCodes);
  C.Define(&000230, &177770, capMmu, @Spl);
  C.Define(&106400, &177700, capMps, @Mtps);
  C.Define(&106700, &177700, capMps, @Mfps);
  C.Define(&006500, &177700, capMmu, @Mfpi);
  C.Define(&006600, &177700, capMmu, @Mtpi);
  C.Define(&106500, &177700, capMmu, @Mfpd);
  C.Define(&106600, &177700, capMmu, @Mtpd);
end;

end.
