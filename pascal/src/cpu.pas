{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ The processor: fetch, decode and execute, operand addressing, traps and
  interrupts. The instructions are in the units CpuBase, CpuEis, CpuFloat and
  CpuCommercial, which unit InstructionSet puts together.

  Decoding is a table with one handler for each of the 65536 opcodes. Every
  instruction costs a few bus cycles plus one for each word or byte it moves.

  An access that fails raises EBusAbort. That stops the instruction where it is;
  Run catches the exception and takes the trap that it asks for. A trap
  instruction only sets a bit in State.TrapRequests, and the most important
  request is taken when the instruction is over.

  Counterpart of pdp11/cpu/core.py, traps.py, trap_requests.py and interrupts.py. }
unit Cpu;

{$mode objfpc}{$H+}{$modeswitch advancedrecords}

interface

uses Profiles, SystemClock, Bus, CpuState, Board;

const
  STACK_YELLOW = &400;        { kernel stack limit without a stack limit register }
  STACK_RED    = &340;

  OP_TRACE_LENGTH = 8;

type
  TCpu = class;
  TInstruction = procedure(C: TCpu);

  TCpu = class(TEventTarget)
  private
    FHandlers: array[0..65535] of TInstruction;
    FSpecificity: array[0..65535] of byte;     { number of opcode bits that Define fixed }
    FTracing: boolean;                         { T was set when the instruction started }
    FCost: longint;
    FOpTrace: array[0..OP_TRACE_LENGTH - 1] of longint;
    FOpCount: int64;
    procedure ServiceInterrupt;
    procedure TakeRequestedTrap;
    procedure EnterVector(Vector: longint; LimitStack: boolean);
    procedure Execute;
    procedure FinishInstruction; inline;
    procedure Wait(StopCycle: int64);
    procedure Abort(Error: EBusAbort);
  public
    Board: TSystemBoard;
    State: TCpuState;
    Clock: TSystemClock;
    Profile: TMachineProfile;
    Op: longint;                 { the instruction being executed }
    OpAddress: longint;          { and its address }
    { WAIT may skip the clock to the next event. Off, it takes one cycle at a time,
      as the Python version does. }
    FastWait: boolean;
    { Cycles spent waiting while nothing but clocks and the console was active.
      Run stops when there are IdleLimit of them; the caller resets the count. }
    IdleCycles: int64;
    IdleLimit: int64;

    constructor Create(ABoard: TSystemBoard);

    { Give the opcodes with (opcode and Mask) = Pattern to Handler. Where two
      definitions overlap, the one with the longer mask wins. Without the
      capability the opcodes are reserved. }
    procedure Define(Pattern, Mask: longint; Cap: TCpuCap; Handler: TInstruction);

    { Execute up to MaxSteps instructions. Stops when the CPU halts and when the
      clock reaches StopCycle. }
    procedure Run(MaxSteps: longint; StopCycle: int64);
    procedure Step;
    procedure FireEvent(Kind: TEventKind); override;

    { -- for the instructions }
    procedure RequestTrap(Request: longint); inline;
    { The address of an operand, or -1 when it is a register (mode 0). Applies
      autoincrement and autodecrement, so call it once per operand. }
    function OperandAddress(Spec: longint; IsByte: boolean): longint;
    { Read and write an operand at the address that OperandAddress gave. }
    function ReadOperand(Spec, Address: longint; IsByte: boolean): longint; inline;
    procedure WriteOperand(Spec, Address, Value: longint; IsByte: boolean); inline;
    { The same, for an instruction that reads its operand and then writes it }
    function ReadForUpdate(Spec, Address: longint; IsByte: boolean): longint; inline;
    procedure WriteUpdated(Spec, Address, Value: longint; IsByte: boolean); inline;
    procedure PushWord(Value: longint);
    function PopWord: longint;
    { SP has gone down: apply the kernel stack limit. May raise EBusAbort. }
    procedure CheckStack(StackPointer: longint);

    { The opcodes that were executed last, the newest one last }
    function RecentOp(Index: integer): longint;
    function RecentOpCount: integer;
  end;

{ Operand specifiers (R7), (R7)+ and -(R7): the operand is part of the instruction
  stream, so that machines with split spaces take it from I space. }
function InIStream(Spec: longint): boolean; inline;

implementation

const
  VECTOR_PIRQ = &240;

type
  TTrapEntry = record
    Vector: longint;
    Clears: longint;       { requests that taking the trap drops }
  end;

const
  { By request bit, highest priority first }
  Traps: array[0..14] of TTrapEntry = (
    (Vector: &004; Clears: TRAP_RED or TRAP_YEL or TRAP_TRC or TRAP_ODD or TRAP_NXM),
    (Vector: &004; Clears: TRAP_ODD or TRAP_YEL or TRAP_TRC),
    (Vector: &250; Clears: TRAP_MME or TRAP_YEL or TRAP_TRC),
    (Vector: &004; Clears: TRAP_NXM or TRAP_YEL or TRAP_TRC),
    (Vector: 0;    Clears: 0),                     { not used }
    (Vector: &004; Clears: TRAP_PRV or TRAP_TRC),
    (Vector: &010; Clears: TRAP_ILL or TRAP_TRC),
    (Vector: &014; Clears: TRAP_BPT or TRAP_TRC),
    (Vector: &020; Clears: TRAP_IOT or TRAP_TRC),
    (Vector: &030; Clears: TRAP_EMT or TRAP_TRC),
    (Vector: &034; Clears: TRAP_TRAP or TRAP_TRC),
    (Vector: &014; Clears: TRAP_TRC),
    (Vector: &004; Clears: TRAP_YEL),
    (Vector: &024; Clears: TRAP_PWRFL),
    (Vector: &244; Clears: TRAP_FPE));

function InIStream(Spec: longint): boolean;
begin
  Result := (Spec = &27) or (Spec = &17) or (Spec = &47);
end;

procedure Reserved(C: TCpu);
begin
  C.RequestTrap(TRAP_ILL);
end;

constructor TCpu.Create(ABoard: TSystemBoard);
var
  i: longint;
begin
  Board := ABoard;
  State := Board.State;
  Clock := Board.Clock;
  Profile := Board.Profile;
  FastWait := true;
  IdleLimit := high(int64);
  for i := 0 to high(FHandlers) do
    FHandlers[i] := @Reserved;
end;

procedure TCpu.Define(Pattern, Mask: longint; Cap: TCpuCap; Handler: TInstruction);
var
  i, Bits: longint;
begin
  if not (Cap in Profile.Caps) then
    Handler := @Reserved;
  Bits := PopCnt(longword(Mask));
  for i := 0 to high(FHandlers) do
    if (i and Mask = Pattern) and (Bits > FSpecificity[i]) then
    begin
      FHandlers[i] := Handler;
      FSpecificity[i] := Bits;
    end;
end;

{ -- running ---------------------------------------------------------------------- }

procedure TCpu.Execute;
begin
  OpAddress := State.R[PC];
  State.InstructionPc := OpAddress;
  State.RegisterChanges := 0;
  FTracing := State.Psw and PSW_T <> 0;
  FCost := 3;
  Op := Board.FetchWord(OpAddress);
  State.R[PC] := (OpAddress + 2) and &177777;
  FOpTrace[FOpCount and (OP_TRACE_LENGTH - 1)] := Op;
  inc(FOpCount);
  if Op and &070000 = &070000 then
    FCost := 5;
  FHandlers[Op](self);
end;

procedure TCpu.FinishInstruction;
begin
  if FTracing then
    RequestTrap(TRAP_TRC);
  if State.TrapRequests <> 0 then
    TakeRequestedTrap;
end;

procedure TCpu.Wait(StopCycle: int64);
var
  Target: int64;
begin
  FCost := 1;
  if State.Psw and PSW_T <> 0 then
  begin
    RequestTrap(TRAP_TRC);
    exit;
  end;
  if not FastWait or (Board.Backplane.DmaMask <> 0) then
    exit;
  Target := Clock.NextDue;
  if Target > StopCycle then
    Target := StopCycle;
  { Not more than a second's worth at a time }
  if Target - Clock.Cycle > 1000000 then
    Target := Clock.Cycle + 1000000;
  dec(Target, Clock.Cycle + Board.CyclesUsed);
  if Target > 1 then
    FCost := Target;
  if (IdleLimit <> high(int64)) and Clock.OnlyBackgroundEvents then
    inc(IdleCycles, FCost);
end;

procedure TCpu.Run(MaxSteps: longint; StopCycle: int64);
var
  Backplane: TBackplane;
begin
  Backplane := Board.Backplane;
  while (MaxSteps > 0) and not State.Halted and (Clock.Cycle < StopCycle)
    and (IdleCycles < IdleLimit) do
    try
      repeat
        dec(MaxSteps);
        Board.CyclesUsed := 0;
        { DMA steals cycles from the CPU: it goes before everything else. }
        if Backplane.DmaMask <> 0 then
          Backplane.ServiceDma;
        if State.TrapRequests <> 0 then
        begin
          FCost := 3;
          TakeRequestedTrap;
        end
        else
        begin
          if Backplane.Changed then
            Backplane.UpdateGrant;
          if (Backplane.GrantLevel > State.Psw shr 5 and 7)
            or (State.Pirq shr 5 and 7 > State.Psw shr 5 and 7) then
          begin
            FCost := 3;
            ServiceInterrupt;
          end
          else if State.Waiting then
            Wait(StopCycle)
          else
          begin
            Execute;
            FinishInstruction;
          end;
        end;
        Clock.Advance(FCost + Board.CyclesUsed);
      until (MaxSteps <= 0) or State.Halted or (Clock.Cycle >= StopCycle)
        or (IdleCycles >= IdleLimit);
    except
      { Only Execute lets one through. }
      on E: EBusAbort do
      begin
        Abort(E);
        FinishInstruction;
        Clock.Advance(FCost + Board.CyclesUsed);
      end;
    end;
end;

procedure TCpu.Step;
begin
  Run(1, high(int64));
end;

procedure TCpu.FireEvent(Kind: TEventKind);
begin
  RequestTrap(TRAP_PWRFL);
end;

function TCpu.RecentOpCount: integer;
begin
  Result := OP_TRACE_LENGTH;
  if FOpCount < OP_TRACE_LENGTH then
    Result := FOpCount;
end;

function TCpu.RecentOp(Index: integer): longint;
begin
  Result := FOpTrace[(FOpCount - RecentOpCount + Index) and (OP_TRACE_LENGTH - 1)];
end;

{ -- traps and interrupts ------------------------------------------------------------ }

procedure TCpu.RequestTrap(Request: longint);
begin
  State.TrapRequests := State.TrapRequests or Request;
end;

procedure TCpu.Abort(Error: EBusAbort);
begin
  RequestTrap(Error.Request);
  State.CpuError := State.CpuError or Error.CpuError;
end;

{ A program interrupt request goes before a device at the same level, and stays
  until software clears it. }
procedure TCpu.ServiceInterrupt;
var
  Level: longint;
begin
  Level := State.Pirq shr 5 and 7;
  if (Level > State.Psw shr 5 and 7) and (Level >= Board.Backplane.GrantLevel) then
    EnterVector(VECTOR_PIRQ, true)
  else
  begin
    Board.Backplane.AcknowledgeGrant;
    EnterVector(Board.Backplane.GrantVector, true);
  end;
end;

procedure TCpu.TakeRequestedTrap;
var
  Bit: longint;
begin
  Bit := BsfDWord(State.TrapRequests);
  State.TrapRequests := State.TrapRequests and not Traps[Bit].Clears;
  EnterVector(Traps[Bit].Vector, (1 shl Bit) and (TRAP_RED or TRAP_YEL) = 0);
end;

{ The new PC and PSW come from kernel D space; the old PSW and PC go on the stack
  of the new mode, and the new previous-mode field records the old mode.

  When the vector cannot be read the CPU halts. When the kernel stack cannot be
  written, the 11/70 and J-11 switch to an emergency stack at 4 and trap through 4;
  other machines halt. }
procedure TCpu.EnterVector(Vector: longint; LimitStack: boolean);
var
  OldPc, OldPsw, NewPc, NewPsw, NewMode, StackPointer: longint;
begin
  State.Waiting := false;
  OldPc := State.R[PC];
  OldPsw := State.Psw;
  if Board.Mmu <> nil then
    Board.Mmu.TrapEntry(Vector);
  try
    NewPc := Board.ReadWordMode(Vector, MODE_KERNEL, false);
    NewPsw := Board.ReadWordMode(Vector + 2, MODE_KERNEL, false);
  except
    on EBusAbort do
    begin
      State.Halted := true;
      exit;
    end;
  end;
  NewMode := MODE_KERNEL;
  if State.Banked then
    NewMode := NewPsw shr 14;
  if not State.Banked or (NewMode = State.Mode) then
    StackPointer := State.R[SP]
  else
    StackPointer := State.Sps[NewMode];
  try
    Board.WriteWordMode((StackPointer - 2) and &177777, OldPsw, NewMode, false);
    Board.WriteWordMode((StackPointer - 4) and &177777, OldPc, NewMode, false);
  except
    on E: EBusAbort do
    begin
      if not State.Banked then
      begin
        State.Halted := true;
        exit;
      end;
      Abort(E);
      if NewMode = MODE_KERNEL then
      begin
        RequestTrap(TRAP_RED);
        State.CpuError := State.CpuError or CPUERR_RED;
        if State.Mode = MODE_KERNEL then
          State.R[SP] := 4
        else
          State.Sps[MODE_KERNEL] := 4;
      end;
      exit;
    end;
  end;
  if State.Banked then
    NewPsw := (NewPsw and not PSW_PREV) or State.Mode shl 12;
  State.LoadPsw(NewPsw);
  State.R[SP] := (StackPointer - 4) and &177777;
  State.R[PC] := NewPc;
  if LimitStack and (State.R[SP] < State.StackLimit + STACK_YELLOW) then
    try
      CheckStack(State.R[SP]);
    except
      on E: EBusAbort do
      begin
        Abort(E);
        exit;
      end;
    end;
  if Board.Mmu <> nil then
    Board.Mmu.TrapDone;
end;

{ The kernel stack must stay above the limit. Just below it the instruction
  completes and then traps (yellow zone). On the 11/70, further down it is aborted
  and the CPU starts an emergency stack at 4 (red zone). }
procedure TCpu.CheckStack(StackPointer: longint);
begin
  if (StackPointer >= State.StackLimit + STACK_YELLOW) or (State.Mode <> MODE_KERNEL)
    or (Profile.StackLimit = slNone) then
    exit;
  if (Profile.StackLimit = slFixed) or (StackPointer >= State.StackLimit + STACK_RED) then
  begin
    RequestTrap(TRAP_YEL);
    State.CpuError := State.CpuError or CPUERR_YELLOW;
    exit;
  end;
  State.R[SP] := 4;
  raise EBusAbort.Create(TRAP_RED, CPUERR_RED);
end;

procedure TCpu.PushWord(Value: longint);
var
  StackPointer: longint;
begin
  StackPointer := (State.R[SP] - 2) and &177777;
  State.R[SP] := StackPointer;
  State.NoteRegisterChange(SP, -2);
  Board.WriteWord(StackPointer, Value);
  if StackPointer < State.StackLimit + STACK_YELLOW then
    CheckStack(StackPointer);
end;

function TCpu.PopWord: longint;
var
  StackPointer: longint;
begin
  StackPointer := State.R[SP];
  Result := Board.ReadWord(StackPointer);
  State.R[SP] := (StackPointer + 2) and &177777;
end;

{ -- operands ------------------------------------------------------------------------- }

function TCpu.OperandAddress(Spec: longint; IsByte: boolean): longint;
var
  Reg, Delta, Index: longint;
begin
  Reg := Spec and 7;
  case Spec shr 3 of
    0:                                           { Rn: no address }
      Result := -1;
    1:                                           { (Rn) }
      Result := State.R[Reg];
    2, 3:                                        { (Rn)+ and @(Rn)+ }
      begin
        { A byte operand steps by 1, but SP and PC always stay even. }
        Delta := 2;
        if IsByte and (Spec < &26) then
          Delta := 1;
        Result := State.R[Reg];
        State.R[Reg] := (Result + Delta) and &177777;
        State.NoteRegisterChange(Reg, Delta);
        if Spec >= &30 then
          Result := Board.ReadWord(Result, Reg = PC);
      end;
    4, 5:                                        { -(Rn) and @-(Rn) }
      begin
        Delta := 2;
        if IsByte and (Spec < &46) then
          Delta := 1;
        Result := (State.R[Reg] - Delta) and &177777;
        State.R[Reg] := Result;
        State.NoteRegisterChange(Reg, -Delta);
        if (Reg = SP) and (Result < State.StackLimit + STACK_YELLOW) then
          CheckStack(Result);
        if Spec >= &50 then
          Result := Board.ReadWord(Result, Reg = PC);
      end;
  else                                           { X(Rn) and @X(Rn) }
    Result := State.R[PC];
    Index := Board.FetchWord(Result);
    State.R[PC] := (Result + 2) and &177777;
    Result := (State.R[Reg] + Index) and &177777;
    if Spec >= &70 then
      Result := Board.ReadWord(Result);
  end;
end;

function TCpu.ReadOperand(Spec, Address: longint; IsByte: boolean): longint;
begin
  if Address < 0 then
  begin
    Result := State.R[Spec and 7];
    if IsByte then
      Result := Result and &377;
  end
  else if IsByte then
    Result := Board.ReadByte(Address, InIStream(Spec))
  else
    Result := Board.ReadWord(Address, InIStream(Spec));
end;

procedure TCpu.WriteOperand(Spec, Address, Value: longint; IsByte: boolean);
begin
  if Address < 0 then
  begin
    if IsByte then
      Value := (State.R[Spec and 7] and &177400) or Value;
    State.R[Spec and 7] := Value;
  end
  else if IsByte then
    Board.WriteByte(Address, Value, InIStream(Spec))
  else
    Board.WriteWord(Address, Value, InIStream(Spec));
end;

function TCpu.ReadForUpdate(Spec, Address: longint; IsByte: boolean): longint;
begin
  if Address < 0 then
  begin
    Result := State.R[Spec and 7];
    if IsByte then
      Result := Result and &377;
  end
  else if IsByte then
    Result := Board.ReadModifyByte(Address, InIStream(Spec))
  else
    Result := Board.ReadModifyWord(Address, InIStream(Spec));
end;

procedure TCpu.WriteUpdated(Spec, Address, Value: longint; IsByte: boolean);
begin
  if Address < 0 then
  begin
    if IsByte then
      Value := (State.R[Spec and 7] and &177400) or Value;
    State.R[Spec and 7] := Value;
  end
  else if IsByte then
    Board.WriteModifiedByte(Address, Value, InIStream(Spec))
  else
    Board.WriteModifiedWord(Address, Value, InIStream(Spec));
end;

end.
