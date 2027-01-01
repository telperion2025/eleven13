{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ Memory management of the 11/70 and the 11/94: 48 page registers (PAR and PDR
  pairs for 8 pages in I and D space for kernel, supervisor and user mode), the
  status registers MMR0-MMR3, and translation from 16-bit virtual to 22-bit
  physical addresses.

  Register addresses:
      SIPDR 172200   SDPDR 172220   SIPAR 172240   SDPAR 172260
      KIPDR 172300   KDPDR 172320   KIPAR 172340   KDPAR 172360
      UIPDR 177600   UDPDR 177620   UIPAR 177640   UDPAR 177660
      MMR0  177572   MMR1  177574   MMR2  177576   MMR3  172516

  PDR: <2:0> access control, <3> expand down, <6> W (page written), <7> A (access
  caused a trap or abort), <14:8> page length in blocks. Access control codes:
      0 3 7   no access: abort
      1       read-only, and trap on read (11/70)
      2       read-only
      4       read/write, and trap on every access (11/70)
      5       read/write, and trap on write (11/70)
      6       read/write
  The J-11 has only 0, 2, 4 (= no access) and 6.

  An ABORT stops the instruction and always vectors through 250. A TRAP lets the
  instruction finish, and only happens while MMR0 <9> is set. MMR0 <15:13> record
  the reason for an abort; while any is set, MMR0 <6:1> (the page), MMR1 and MMR2
  are frozen, so that the operating system can restart the instruction.

  Counterpart of pdp11/cpu/mmu.py. }
unit Mmu;

{$mode objfpc}{$H+}

interface

uses Bus, CpuState, StateIO;

const
  MMR0_MME    = &000001;     { memory management enable }
  MMR0_PAGE   = &000176;     { mode, space and page of the aborted access }
  MMR0_IC     = &000200;     { instruction complete: 0 while a trap is being taken }
  MMR0_TENB   = &001000;     { memory management trap enable }
  MMR0_TRAP   = &010000;     { a memory management trap happened }
  MMR0_RO     = &020000;     { abort: write to a read-only page }
  MMR0_PL     = &040000;     { abort: page length }
  MMR0_NR     = &100000;     { abort: no access }
  MMR0_FREEZE = MMR0_RO or MMR0_PL or MMR0_NR;
  MMR0_WRITABLE = &171401;

  MMR3_M22E   = &020;        { 22-bit mapping }
  MMR3_BME    = &040;        { Unibus map enable }
  { D-space enable bit for each mode }
  MMR3_DSPACE: array[0..3] of longint = (&4, &2, 0, &1);

  PDR_ACF = &000007;
  PDR_ED  = &000010;
  PDR_W   = &000100;
  PDR_A   = &000200;
  PDR_PLF = &077400;

  IOPAGE_22 = &17760000;     { the I/O page in 22-bit addresses }

type
  { What differs between the 11/70 and the J-11 }
  TMmuModel = record
    HasTraps: boolean;       { codes 1, 4 and 5 trap, and MMR2 records trap vectors }
    PdrMask, Mmr0Mask, Mmr3Mask: longint;
  end;

  { Position of a page register: mode shl 4, D space 8, page. It is also the
    value of MMR0 <6:1> after an abort on that page. }
  TPageRegisters = array[0..63] of longint;

  TMmuRegisters = record
    Mmr0, Mmr3: longint;
    FrozenMmr1, FrozenMmr2: longint;
    Par, Pdr: TPageRegisters;
  end;

  TMmu = class
  private
    FState: TCpuState;
    function Frozen: boolean; inline;
    procedure Freeze;
    procedure CheckAccess(Va, Index: longint; IsWrite: boolean);
    procedure Abort(Reason, Index: longint);
    function LengthError(Va, PdrValue: longint): boolean; inline;
  public
    Model: TMmuModel;
    Registers: TMmuRegisters;
    constructor Create(const AModel: TMmuModel; AState: TCpuState);
    function Mmr1: longint;
    function Mmr2: longint;
    procedure WriteMmr0(Value: longint);
    procedure WriteMmr3(Value: longint);
    { A trap or interrupt sequence starts and ends (11/70). }
    procedure TrapEntry(Vector: longint);
    procedure TrapDone;
    { The RESET instruction. The page registers keep their contents. }
    procedure Reset;
    { Physical address for a virtual one. Raises EBusAbort. }
    function Translate(Va, Mode: longint; ISpace, IsWrite: boolean): longint;
    procedure State(Archive: TStateArchive);
  end;

  TMmr012Window = class(TBusDevice)
  private
    FMmu: TMmu;
  public
    constructor Create(AMmu: TMmu);
    function ReadWord(Offset: longint): longint; override;
    procedure WriteWord(Offset, Value: longint); override;
  end;

  TMmr3Window = class(TBusDevice)
  private
    FMmu: TMmu;
  public
    constructor Create(AMmu: TMmu);
    function ReadWord(Offset: longint): longint; override;
    procedure WriteWord(Offset, Value: longint); override;
    procedure WriteByte(Offset, Value: longint); override;
  end;

  { Eight PARs or PDRs for one mode and space }
  TPageRegisterWindow = class(TBusDevice)
  private
    FMmu: TMmu;
    FFirst: longint;
    FIsPar: boolean;
  public
    constructor Create(AMmu: TMmu; ABase, First: longint; IsPar: boolean);
    function ReadWord(Offset: longint): longint; override;
    procedure WriteWord(Offset, Value: longint); override;
  end;

const
  KB11_MMU: TMmuModel = (HasTraps: true; PdrMask: &077717; Mmr0Mask: &171777; Mmr3Mask: &67);
  J11_MMU: TMmuModel = (HasTraps: false; PdrMask: &177516; Mmr0Mask: &160177; Mmr3Mask: &77);

  { The windows of page registers, in the order in which they are attached }
  PageRegisterWindows: array[0..11] of record
    Base, First: longint;
    IsPar: boolean;
  end = (
    (Base: &172200; First: &20; IsPar: false), (Base: &172220; First: &30; IsPar: false),
    (Base: &172240; First: &20; IsPar: true),  (Base: &172260; First: &30; IsPar: true),
    (Base: &172300; First: &00; IsPar: false), (Base: &172320; First: &10; IsPar: false),
    (Base: &172340; First: &00; IsPar: true),  (Base: &172360; First: &10; IsPar: true),
    (Base: &177600; First: &60; IsPar: false), (Base: &177620; First: &70; IsPar: false),
    (Base: &177640; First: &60; IsPar: true),  (Base: &177660; First: &70; IsPar: true));

implementation

constructor TMmu.Create(const AModel: TMmuModel; AState: TCpuState);
begin
  Model := AModel;
  FState := AState;
end;

function TMmu.Frozen: boolean;
begin
  Result := Registers.Mmr0 and MMR0_FREEZE <> 0;
end;

function TMmu.Mmr1: longint;
begin
  if Frozen then
    Result := Registers.FrozenMmr1
  else
    Result := FState.RegisterChanges and &177777;
end;

function TMmu.Mmr2: longint;
begin
  if Frozen then
    Result := Registers.FrozenMmr2
  else
    Result := FState.InstructionPc;
end;

procedure TMmu.Freeze;
begin
  Registers.FrozenMmr1 := Mmr1;
  Registers.FrozenMmr2 := Mmr2;
end;

procedure TMmu.WriteMmr0(Value: longint);
var
  New: longint;
begin
  New := (Registers.Mmr0 and not MMR0_WRITABLE)
    or (Value and Model.Mmr0Mask and MMR0_WRITABLE);
  if (New and MMR0_FREEZE <> 0) and not Frozen then
    Freeze;
  Registers.Mmr0 := New;
end;

procedure TMmu.WriteMmr3(Value: longint);
begin
  Registers.Mmr3 := Value and Model.Mmr3Mask;
end;

procedure TMmu.TrapEntry(Vector: longint);
begin
  if not Model.HasTraps then
    exit;
  FState.InstructionPc := Vector;
  Registers.Mmr0 := Registers.Mmr0 and not MMR0_IC;
end;

procedure TMmu.TrapDone;
begin
  Registers.Mmr0 := Registers.Mmr0 or MMR0_IC;
end;

procedure TMmu.Reset;
begin
  Registers.Mmr0 := 0;
  Registers.Mmr3 := 0;
end;

{ A page that grows up ends above its length, one that grows down below it. }
function TMmu.LengthError(Va, PdrValue: longint): boolean;
var
  Block, Limit: longint;
begin
  Block := Va and &17700;
  Limit := (PdrValue and PDR_PLF) shr 2;
  if PdrValue and PDR_ED <> 0 then
    Result := Block < Limit
  else
    Result := Block > Limit;
end;

function TMmu.Translate(Va, Mode: longint; ISpace, IsWrite: boolean): longint;
var
  Index, PdrValue, Access: longint;
begin
  if Registers.Mmr0 and MMR0_MME = 0 then
  begin
    if Va < &160000 then
      exit(Va);
    exit(Va or &17600000);
  end;
  Index := Mode shl 4 or Va shr 13;
  if not ISpace and (Registers.Mmr3 and MMR3_DSPACE[Mode] <> 0) then
    Index := Index or 8;
  PdrValue := Registers.Pdr[Index];
  Access := PdrValue and PDR_ACF;
  if (Access <> 6) and (IsWrite or (Access <> 2)) then
    CheckAccess(Va, Index, IsWrite);
  if LengthError(Va, PdrValue) then
    Abort(MMR0_PL, Index);
  if IsWrite then
    Registers.Pdr[Index] := Registers.Pdr[Index] or PDR_W;
  Result := (Registers.Par[Index] shl 6 + Va and &17777) and &17777777;
  if Registers.Mmr3 and MMR3_M22E = 0 then
  begin
    Result := Result and &777777;
    if Result >= &760000 then
      Result := Result or &17000000;
  end;
end;

{ Access codes other than plain read/write: trap, abort, or allow. }
procedure TMmu.CheckAccess(Va, Index: longint; IsWrite: boolean);
var
  Access, Reason: longint;
begin
  Access := Registers.Pdr[Index] and PDR_ACF;
  if Model.HasTraps then
  begin
    if (Access = 4) or (IsWrite and (Access = 5)) or (not IsWrite and (Access = 1)) then
    begin
      Registers.Pdr[Index] := Registers.Pdr[Index] or PDR_A;
      if Registers.Mmr0 and MMR0_TENB <> 0 then
      begin
        if not Frozen then
          Registers.Mmr0 := (Registers.Mmr0 and not MMR0_PAGE) or Index shl 1;
        Registers.Mmr0 := Registers.Mmr0 or MMR0_TRAP;
        FState.TrapRequests := FState.TrapRequests or TRAP_MME;
      end;
      exit;
    end;
    if Access = 5 then
      exit;                              { reading a trap-on-write page }
  end;
  if IsWrite and ((Access = 1) or (Access = 2)) then
    Reason := MMR0_RO
  else
    Reason := MMR0_NR;
  if LengthError(Va, Registers.Pdr[Index]) then
    Reason := Reason or MMR0_PL;
  Abort(Reason, Index);
end;

procedure TMmu.Abort(Reason, Index: longint);
begin
  if not Frozen then
  begin
    Freeze;
    Registers.Mmr0 := (Registers.Mmr0 and not MMR0_PAGE) or Index shl 1;
  end;
  Registers.Mmr0 := Registers.Mmr0 or Reason;
  Registers.Pdr[Index] := Registers.Pdr[Index] or PDR_A;
  raise EBusAbort.Create(TRAP_MME, 0);
end;

procedure TMmu.State(Archive: TStateArchive);
begin
  Archive.Int('mmr0', Registers.Mmr0);
  Archive.Int('mmr3', Registers.Mmr3);
  Archive.Int('frozen_mmr1', Registers.FrozenMmr1);
  Archive.Int('frozen_mmr2', Registers.FrozenMmr2);
  Archive.Ints('par', Registers.Par);
  Archive.Ints('pdr', Registers.Pdr);
end;

{ -- register windows --------------------------------------------------------- }

constructor TMmr012Window.Create(AMmu: TMmu);
begin
  inherited Create(nil, 'MMR0-2', &177572, 6);
  FMmu := AMmu;
end;

function TMmr012Window.ReadWord(Offset: longint): longint;
begin
  case Offset of
    0: Result := FMmu.Registers.Mmr0 and FMmu.Model.Mmr0Mask;
    2: Result := FMmu.Mmr1;
  else
    Result := FMmu.Mmr2;
  end;
end;

{ MMR1 and MMR2 are read-only. }
procedure TMmr012Window.WriteWord(Offset, Value: longint);
begin
  if Offset = 0 then
    FMmu.WriteMmr0(Value);
end;

constructor TMmr3Window.Create(AMmu: TMmu);
begin
  inherited Create(nil, 'MMR3', &172516, 2);
  FMmu := AMmu;
end;

function TMmr3Window.ReadWord(Offset: longint): longint;
begin
  Result := FMmu.Registers.Mmr3;
end;

procedure TMmr3Window.WriteWord(Offset, Value: longint);
begin
  FMmu.WriteMmr3(Value);
end;

{ The high byte is not implemented. }
procedure TMmr3Window.WriteByte(Offset, Value: longint);
begin
  if Offset = 0 then
    FMmu.WriteMmr3(Value);
end;

constructor TPageRegisterWindow.Create(AMmu: TMmu; ABase, First: longint; IsPar: boolean);
const
  Kinds: array[boolean] of string = ('PDR', 'PAR');
  Spaces = 'ID';
  Modes = 'KS?U';
begin
  inherited Create(nil,
    Kinds[IsPar] + Spaces[1 + First shr 3 and 1] + Modes[1 + First shr 4], ABase, &20);
  FMmu := AMmu;
  FFirst := First;
  FIsPar := IsPar;
end;

function TPageRegisterWindow.ReadWord(Offset: longint): longint;
var
  Index: longint;
begin
  Index := FFirst + Offset shr 1;
  if FIsPar then
    Result := FMmu.Registers.Par[Index]
  else
    Result := FMmu.Registers.Pdr[Index] and FMmu.Model.PdrMask;
end;

{ Writing either register clears A and W. }
procedure TPageRegisterWindow.WriteWord(Offset, Value: longint);
var
  Index: longint;
begin
  Index := FFirst + Offset shr 1;
  if FIsPar then
  begin
    FMmu.Registers.Par[Index] := Value;
    FMmu.Registers.Pdr[Index] := FMmu.Registers.Pdr[Index] and not (PDR_A or PDR_W);
  end
  else
    FMmu.Registers.Pdr[Index] := Value and FMmu.Model.PdrMask and not (PDR_A or PDR_W);
end;

end.
