{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ The registers of the processor: everything that a snapshot has to keep.

  On machines with memory management R6 exists once per mode, and R0-R5 come in
  two sets selected by PSW <11>. R always holds the registers in use; Sps and
  OtherSet hold the ones that are not. Every PSW change that can affect the mode
  or the register set goes through LoadPsw.

  Counterpart of pdp11/cpu/registers.py. }
unit CpuState;

{$mode objfpc}{$H+}

interface

uses FloatArith, StateIO;

const
  PSW_C    = &000001;
  PSW_V    = &000002;
  PSW_Z    = &000004;
  PSW_N    = &000010;
  PSW_NZV  = PSW_N or PSW_Z or PSW_V;
  PSW_CC   = PSW_NZV or PSW_C;
  PSW_T    = &000020;       { trace trap after each instruction }
  PSW_IPL  = &000340;       { priority level }
  PSW_RS   = &004000;       { register set }
  PSW_PREV = &030000;       { previous mode }
  PSW_CURR = &140000;       { current mode }

  MODE_KERNEL     = 0;
  MODE_SUPERVISOR = 1;
  MODE_USER       = 3;

  SP = 6;
  PC = 7;

type
  TCpuState = class
  public
    R: array[0..7] of longint;        { always 0..177777 }
    Psw: longint;
    PswMask: longint;                 { bits that this machine implements }
    TrapRequests: longint;            { TRAP_... bits, taken by TCpu }
    Halted: boolean;
    Waiting: boolean;                 { WAIT: until the next interrupt }
    Banked: boolean;                  { the machine has modes and register sets }
    Sps: array[0..3] of longint;
    OtherSet: array[0..5] of longint;
    CpuError: longint;                { CPU error register (177766) }
    StackLimit: longint;              { stack limit register (177774) }
    Pirq: longint;                    { program interrupt requests (177772) }
    { What memory management needs to restart an instruction (MMR1 and MMR2) }
    RegisterChanges: longint;
    InstructionPc: longint;
    Fp: TFloatUnit;
    constructor Create(ABanked: boolean; APswMask: longint);
    destructor Destroy; override;
    function Mode: longint; inline;
    { Load the whole PSW, switching stack pointer and register set to match. }
    procedure LoadPsw(Value: longint);
    { How RTI and RTT load it outside kernel mode: the priority is kept, and the
      modes and the register set can only gain bits. }
    procedure LoadPswProtected(Value: longint);
    { Record an autoincrement or autodecrement for MMR1. }
    procedure NoteRegisterChange(Reg, Delta: longint); inline;
    procedure State(Archive: TStateArchive);
  end;

implementation

constructor TCpuState.Create(ABanked: boolean; APswMask: longint);
begin
  Banked := ABanked;
  PswMask := APswMask;
  Fp := TFloatUnit.Create(@TrapRequests);
end;

destructor TCpuState.Destroy;
begin
  Fp.Free;
  inherited;
end;

function TCpuState.Mode: longint;
begin
  Result := Psw shr 14;
end;

procedure TCpuState.LoadPsw(Value: longint);
var
  Old, i, Swap: longint;
begin
  Old := Psw;
  Value := Value and PswMask;
  Psw := Value;
  if not Banked then
    exit;
  if (Old xor Value) and PSW_CURR <> 0 then
  begin
    Sps[Old shr 14] := R[SP];
    R[SP] := Sps[Value shr 14];
  end;
  if (Old xor Value) and PSW_RS <> 0 then
    for i := 0 to 5 do
    begin
      Swap := R[i];
      R[i] := OtherSet[i];
      OtherSet[i] := Swap;
    end;
end;

procedure TCpuState.LoadPswProtected(Value: longint);
begin
  LoadPsw((Value and PswMask and not PSW_IPL)
    or (Psw and (PSW_CURR or PSW_PREV or PSW_RS or PSW_IPL)));
end;

procedure TCpuState.NoteRegisterChange(Reg, Delta: longint);
var
  Change: longint;
begin
  Change := (Delta and &37) shl 3 or Reg;
  if RegisterChanges <> 0 then
    Change := Change shl 8 or RegisterChanges;
  RegisterChanges := Change;
end;

procedure TCpuState.State(Archive: TStateArchive);
var
  Part: TStateArchive;
begin
  Archive.Ints('R', R);
  Archive.Int('psw', Psw);
  Archive.Bool('halted', Halted);
  Archive.Bool('waiting', Waiting);
  Archive.Bool('banked', Banked);
  Archive.Ints('sps', Sps);
  Archive.Ints('other_set', OtherSet);
  Archive.Int('trap_requests', TrapRequests);
  Archive.Int('cpu_error', CpuError);
  Archive.Int('stack_limit', StackLimit);
  Archive.Int('pirq', Pirq);
  Archive.Int('register_changes', RegisterChanges);
  Archive.Int('instruction_pc', InstructionPc);
  Part := Archive.BeginPart('fp');
  Fp.State(Part);
  Archive.EndPart('fp', Part);
end;

end.
