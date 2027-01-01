{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ TU45 magnetic tapes on the 11/70's second RH70, at 172440, behind a TM02 formatter.

  Registers of the formatter:
    +6  TUFC  frame count, two's complement for spacing and writing; frames read
    +12 TUFS  status                    +14 TUER  errors
    +24 TUMR  maintenance               +26 TUDT  drive type
    +30 TUSN  serial number
    +32 TUTC  <14> frame count written, <13> drive number written, <10:8> density,
              <7:4> format, <2:0> drive

  The formatter carries out one command at a time for the drive selected in TUTC,
  except that a rewinding drive needs it no longer. It asks for attention at the end of
  a command without data, at the end of a rewind and after an error.

  The interrupt vector, 224, is also that of the TM11: a machine has one or the other.

  Counterpart of pdp11/devices/rh70_tu.py. }
unit Rh70Tape;

{$mode objfpc}{$H+}

interface

uses SysUtils, Math, SystemClock, Bus, StateIO, DiskImages, Rh70;

const
  TU_BASE = &172440;
  TU_DRIVES = 8;

type
  TTapeDrive = record
    Tape: TTapeImage;                { nil: no tape }
    Density: longint;                { set by the first command }
    RewoundAt: int64;                { when a rewind ends, or NO_TIME }
  end;
  PTapeDrive = ^TTapeDrive;

  TTu45 = class(TMassbusController)
  private
    FDrives: array of TTapeDrive;
    FControl: longint;               { TUTC }
    FFunction: longint;
    FGo: boolean;                    { a command is running }
    FFrameCount, FError, FMaintenance: longint;
    FFlags: longint;                 { bits of TUFS that stay until they are cleared }
    function Drive: PTapeDrive;
    function Tape: TTapeImage;
    function Status: longint;
    function Rewinding: boolean;
    function Refusal(Func: longint): longint;
    function CoreDumpFormat: boolean;
    procedure SetError(Bit: longint);
    function NextRecord(out Data: TBytes): TTapeStep;
    procedure RecordReady;
    procedure Space;
    procedure ReadRecord;
    procedure EndCommand;
  protected
    procedure HandleEvent(Kind: TEventKind); override;
    procedure ResetDrives; override;
    function UnitExists(Number: longint): boolean; override;
    function AttentionSummary: longint; override;
    procedure ClearAttention(Mask: longint); override;
    function DriveCs1: longint; override;
    function ReadDrive(Reg: longint): longint; override;
    procedure WriteDrive(Reg, Value: longint); override;
    function Command(Func: longint; Go: boolean): boolean; override;
    procedure BufferDone(Stop: boolean); override;
    procedure Finish(DriveError: boolean); override;
  public
    constructor Create(AClock: TSystemClock; ADma: TDmaHost; const Tapes: array of TTapeImage);
    procedure State(Archive: TStateArchive); override;
    { The tape on drive 0, and the formatter set up as the boot PROM does it }
    function BootTape: TTapeImage;
  end;

implementation

uses EmuErrors, Tm11;

const
  TUFC  = &06;
  TUFS  = &12;
  TUER  = &14;
  TUMR  = &24;
  TUDT  = &26;
  TUSN  = &30;
  TUTC  = &32;
  TUBAE = &34;
  WINDOW = &40;

  FN_NOP           = &00;
  FN_UNLOAD        = &01;
  FN_REWIND        = &03;
  FN_DRIVE_CLEAR   = &04;
  FN_PRESET        = &10;
  FN_ERASE         = &12;
  FN_WRITE_MARK    = &13;
  FN_SPACE_FORWARD = &14;
  FN_SPACE_REVERSE = &15;
  FN_CHECK_FORWARD = &24;
  FN_CHECK_REVERSE = &27;
  FN_WRITE         = &30;
  FN_READ_FORWARD  = &34;
  FN_READ_REVERSE  = &37;

  ReverseFunctions = [FN_SPACE_REVERSE, FN_CHECK_REVERSE, FN_READ_REVERSE];
  Writes  = [FN_WRITE, FN_WRITE_MARK, FN_ERASE];
  Checks  = [FN_CHECK_FORWARD, FN_CHECK_REVERSE];
  Reads   = [FN_READ_FORWARD, FN_READ_REVERSE] + Checks;
  Spacing = [FN_SPACE_FORWARD, FN_SPACE_REVERSE];

  FS_START     = &000002;          { beginning of tape }
  FS_MARK      = &000004;          { tape mark read }
  FS_IDENTITY  = &000010;          { 1600 bpi mark seen at the start of the tape }
  FS_1600      = &000040;
  FS_CHANGED   = &000100;          { a rewind has finished }
  FS_READY     = &000200;
  FS_PRESENT   = &000400;
  FS_LOCKED    = &004000;

  ER_FUNCTION    = &000001;        { illegal function, or the drive is busy }
  ER_REGISTER    = &000004;        { register written during a command }
  ER_FORMAT      = &000020;
  ER_FRAME_COUNT = &001000;        { the record is shorter than expected }
  ER_IMPOSSIBLE  = &004000;
  ER_NO_RECORD   = &020000;
  ER_NO_TAPE     = &040000;

  TC_DRIVE         = &000007;
  TC_DRIVE_WRITTEN = &020000;
  TC_COUNT_WRITTEN = &040000;
  TC_RW            = &013777;
  TC_STANDARD      = &14;          { a word is two frames, low byte first }
  TC_CORE_DUMP     = &15;          { a word is four frames of 4 bits, lowest first }
  TC_PRESET        = 3 shl 8 or TC_STANDARD shl 4;     { 800 bpi }
  DENSITY_1600     = 4;

  VECTOR_TU = &224;

constructor TTu45.Create(AClock: TSystemClock; ADma: TDmaHost;
  const Tapes: array of TTapeImage);
var
  i: integer;
begin
  if length(Tapes) > TU_DRIVES then
    raise EUserError.CreateFmt('the TM02 takes at most %d tape drives', [TU_DRIVES]);
  SetLength(FDrives, Max(1, length(Tapes)));
  for i := 0 to high(Tapes) do
    FDrives[i].Tape := Tapes[i];
  inherited Create(AClock, ADma, 'TU45', TU_BASE, WINDOW, VECTOR_TU, TUBAE);
end;

procedure TTu45.ResetDrives;
var
  i: integer;
begin
  FFunction := 0;
  FGo := false;
  FFrameCount := 0;
  FError := 0;
  FMaintenance := 0;
  FControl := FControl and not TC_COUNT_WRITTEN;
  FFlags := 0;
  for i := 0 to high(FDrives) do
    FDrives[i].RewoundAt := NO_TIME;
end;

{ The drive selected in TUTC, or nil }
function TTu45.Drive: PTapeDrive;
begin
  Result := nil;
  if FControl and TC_DRIVE <= high(FDrives) then
    Result := @FDrives[FControl and TC_DRIVE];
end;

function TTu45.Tape: TTapeImage;
begin
  Result := nil;
  if Drive <> nil then
    Result := Drive^.Tape;
end;

function TTu45.Rewinding: boolean;
begin
  Result := (Drive <> nil) and (Drive^.RewoundAt <> NO_TIME);
end;

function TTu45.CoreDumpFormat: boolean;
begin
  Result := FControl shr 4 and &17 = TC_CORE_DUMP;
end;

{ -- registers -------------------------------------------------------------------------------- }

{ There is one formatter. }
function TTu45.UnitExists(Number: longint): boolean;
begin
  Result := Number = 0;
end;

function TTu45.Status: longint;
var
  Busy: boolean;
begin
  Result := FS_PRESENT or FFlags;
  if FError <> 0 then
    Result := Result or DS_ERROR;
  Busy := Rewinding or FGo;
  if not Busy then
    Result := Result or FS_READY;
  if Tape = nil then
    exit;
  Result := Result or DS_ONLINE;
  if Rewinding or (FGo and (FFunction in Spacing)) then
    Result := Result or DS_MOVING;
  if Drive^.Density = DENSITY_1600 then
    Result := Result or FS_1600;
  if not Tape.Writable then
    Result := Result or FS_LOCKED;
  if Tape.AtStart and not Busy then
    Result := Result or FS_START;
end;

function TTu45.AttentionSummary: longint;
begin
  Result := (FFlags and DS_ATTENTION) shr 15;
end;

procedure TTu45.ClearAttention(Mask: longint);
begin
  if odd(Mask) then
    FFlags := FFlags and not DS_ATTENTION;
end;

function TTu45.DriveCs1: longint;
begin
  Result := FFunction shl 1;
  if FGo then
    Result := Result or CS1_GO;
end;

function TTu45.ReadDrive(Reg: longint): longint;
begin
  Result := 0;
  case Reg of
    TUFC: Result := FFrameCount;
    TUFS: Result := Status;
    TUER: Result := FError;
    TUMR: Result := FMaintenance;
    TUDT:
      if Drive <> nil then
        Result := &142012                    { TU45 }
      else
        Result := &140010;                   { no such drive }
    TUSN:
      if Drive <> nil then
        Result := &40 or (FControl and TC_DRIVE + 1);
    TUTC: Result := FControl;
  end;
end;

procedure TTu45.WriteDrive(Reg, Value: longint);
begin
  if Reg = TUMR then
    FMaintenance := Value
  else if FGo then
    SetError(ER_REGISTER)
  else if Reg = TUFC then
  begin
    FFrameCount := Value;
    FControl := FControl or TC_COUNT_WRITTEN;
  end
  else if Reg = TUTC then
    FControl := (FControl and not TC_RW) or (Value and TC_RW) or TC_DRIVE_WRITTEN;
end;

procedure TTu45.SetError(Bit: longint);
begin
  FError := FError or Bit;
  FFlags := FFlags or DS_ATTENTION;
end;

{ -- commands --------------------------------------------------------------------------------- }

function TTu45.Command(Func: longint; Go: boolean): boolean;
var
  Problem: longint;
begin
  Result := false;
  if FGo then
  begin
    SetError(ER_REGISTER);
    exit;
  end;
  FFunction := Func;
  if not Go then
    exit;
  if (Func <> FN_DRIVE_CLEAR) and ((FError <> 0) or Rewinding) then
    Problem := ER_FUNCTION
  else
    Problem := Refusal(Func);
  if Problem <> 0 then
  begin
    SetError(Problem);
    exit;
  end;
  FFlags := FFlags and not DS_ATTENTION;
  FControl := FControl and not TC_DRIVE_WRITTEN;
  case Func of
    FN_NOP: ;
    FN_DRIVE_CLEAR:
      begin
        FError := 0;
        FControl := FControl and not TC_COUNT_WRITTEN;
        FFlags := FFlags and not (FS_CHANGED or FS_IDENTITY);
        if Drive <> nil then
          Drive^.RewoundAt := NO_TIME;
      end;
    FN_PRESET:
      begin
        FControl := TC_PRESET;
        FFlags := FFlags and not FS_MARK;
        FDrives[0].RewoundAt := NO_TIME;
        if FDrives[0].Tape <> nil then
          FDrives[0].Tape.Rewind;
      end;
    FN_REWIND, FN_UNLOAD:
      begin
        FFlags := FFlags and not FS_MARK;
        if Func = FN_UNLOAD then
          Drive^.Tape := nil;
        Drive^.RewoundAt := FClock.Cycle + REWIND_CYCLES;
        FClock.Schedule(REWIND_CYCLES, self, evRewound);
      end;
  else
    FFlags := FFlags and not (FS_MARK or FS_IDENTITY);
    if not (Func in Spacing) and (Drive^.Density = 0) then
      Drive^.Density := FControl shr 8 and 7;
    FGo := true;
    FClock.Schedule(RECORD_CYCLES, self, evRecordReady);
  end;
  Result := true;
end;

{ The error bit that says why the selected drive cannot carry out a function, or 0 }
function TTu45.Refusal(Func: longint): longint;
begin
  Result := 0;
  if Func in [FN_NOP, FN_DRIVE_CLEAR, FN_PRESET] then
    exit;
  if not (Func in [FN_REWIND, FN_UNLOAD] + Spacing + Writes + Reads) then
    exit(ER_FUNCTION);
  if Tape = nil then
    exit(ER_NO_TAPE);
  if ((Func in Spacing + [FN_WRITE]) and (FControl and TC_COUNT_WRITTEN = 0))
    or ((Func in ReverseFunctions) and Tape.AtStart)
    or ((Func in Writes) and not Tape.Writable) then
    exit(ER_IMPOSSIBLE);
  if (Func in Writes + Reads) and not (FControl shr 4 and &17 in [TC_STANDARD, TC_CORE_DUMP]) then
    exit(ER_FORMAT);
end;

procedure TTu45.HandleEvent(Kind: TEventKind);
var
  i: integer;
begin
  if Kind = evRecordReady then
  begin
    RecordReady;
    exit;
  end;
  for i := 0 to high(FDrives) do                  { some drive has finished rewinding }
    with FDrives[i] do
      if (RewoundAt <> NO_TIME) and (RewoundAt <= FClock.Cycle) then
      begin
        RewoundAt := NO_TIME;
        if Tape <> nil then
          Tape.Rewind;
        FFlags := FFlags or DS_ATTENTION or FS_CHANGED;
      end;
end;

{ The tape has come up to speed, or passed one record. }
procedure TTu45.RecordReady;
var
  Buffer: TBytes;
  Frames, FramesPerWord: longint;
begin
  if FFunction in Spacing then
    Space
  else if FFunction = FN_WRITE then
  begin
    FramesPerWord := 2;
    if CoreDumpFormat then
      FramesPerWord := 4;
    Frames := &200000 - FFrameCount;
    Buffer := nil;
    SetLength(Buffer, 2 * Min(&200000 - FWc, (Frames + FramesPerWord - 1) div FramesPerWord));
    Move(Buffer, dirFromMemory);
  end
  else if FFunction in Reads then
    ReadRecord
  else
  begin
    if FFunction = FN_WRITE_MARK then
      Tape.WriteMark;
    EndCommand;
  end;
end;

function TTu45.NextRecord(out Data: TBytes): TTapeStep;
begin
  if FFunction in ReverseFunctions then
    Result := Tape.SpaceBack(Data)
  else
    Result := Tape.ReadForward(Data);
  if Result = tsMark then
    FFlags := FFlags or FS_MARK;
end;

procedure TTu45.Space;
var
  Data: TBytes;
  Step: TTapeStep;
begin
  Step := NextRecord(Data);
  FFrameCount := (FFrameCount + 1) and &177777;
  if (Step = tsRecord) and (FFrameCount <> 0) then
  begin
    FClock.Schedule(RECORD_CYCLES, self, evRecordReady);
    exit;
  end;
  if (Step = tsEnd) and (FFunction = FN_SPACE_FORWARD) then
    SetError(ER_NO_RECORD);
  if FFrameCount <> 0 then
    SetError(ER_FRAME_COUNT)
  else
    FControl := FControl and not TC_COUNT_WRITTEN;
  EndCommand;
end;

{ End a command that moves no data. }
procedure TTu45.EndCommand;
begin
  FGo := false;
  FFlags := FFlags or DS_ATTENTION;
end;

procedure TTu45.ReadRecord;
var
  Frames, Buffer: TBytes;
  Step: TTapeStep;
  i, Last: longint;
  Swap: byte;
begin
  FFrameCount := 0;
  if (Drive^.Density = DENSITY_1600) and Tape.AtStart then
    FFlags := FFlags or FS_IDENTITY;
  Step := NextRecord(Frames);
  if (Step <> tsRecord) or (length(Frames) = 0) then
  begin
    if Step = tsMark then
      SetError(ER_FRAME_COUNT)
    else
      SetError(ER_NO_RECORD);
    Finish(Step <> tsMark);
    exit;
  end;
  FFrameCount := length(Frames) and &177777;
  if FFunction in ReverseFunctions then
  begin
    Frames := copy(Frames);
    Last := high(Frames);
    for i := 0 to Last div 2 do
    begin
      Swap := Frames[i];
      Frames[i] := Frames[Last - i];
      Frames[Last - i] := Swap;
    end;
  end;
  Buffer := nil;
  if CoreDumpFormat then
  begin
    SetLength(Buffer, (length(Frames) + 3) div 4 * 2);
    for i := 0 to high(Frames) do
      Buffer[i div 2] := Buffer[i div 2] or (Frames[i] and 15) shl (4 * (i and 1));
  end
  else
  begin
    Buffer := copy(Frames);
    SetLength(Buffer, (length(Frames) + 1) div 2 * 2);
  end;
  if 2 * (&200000 - FWc) > length(Buffer) then
    SetError(ER_FRAME_COUNT);
  if FFunction in Checks then
    Move(Buffer, dirCompare)
  else
    Move(Buffer, dirToMemory);
end;

procedure TTu45.BufferDone(Stop: boolean);
var
  Frames: TBytes;
  i: longint;
begin
  if FFunction = FN_WRITE then
  begin
    Frames := copy(FBuffer, 0, 2 * FPosition);
    if CoreDumpFormat then
    begin
      SetLength(Frames, 4 * FPosition);
      for i := 0 to high(Frames) do
        Frames[i] := FBuffer[i div 2] shr (4 * (i and 1)) and 15;
    end;
    if length(Frames) > &200000 - FFrameCount then
      SetLength(Frames, &200000 - FFrameCount);
    Tape.WriteRecord(Frames);
    FFrameCount := (FFrameCount + length(Frames)) and &177777;
    if FFrameCount = 0 then
      FControl := FControl and not TC_COUNT_WRITTEN;
  end;
  Finish(false);
end;

procedure TTu45.Finish(DriveError: boolean);
begin
  FGo := false;
  inherited Finish(DriveError);
end;

procedure TTu45.State(Archive: TStateArchive);
var
  Item: TStateArchive;
  At: longint;
  i: integer;
begin
  inherited State(Archive);
  Archive.Int('function', FFunction);
  Archive.Bool('go', FGo);
  Archive.Int('frame_count', FFrameCount);
  Archive.Int('error', FError);
  Archive.Int('maintenance', FMaintenance);
  Archive.Int('tape_control', FControl);
  Archive.Int('flags', FFlags);
  if not Archive.Saving and (Archive.ListCount('drives') <> length(FDrives)) then
    raise EUserError.CreateFmt('the snapshot has %d TU45 drives, this machine %d',
      [Archive.ListCount('drives'), length(FDrives)]);
  for i := 0 to high(FDrives) do
    with FDrives[i] do
    begin
      Item := Archive.BeginItem('drives', i);
      Item.Int('density', Density);
      Item.OptTime('rewound_at', RewoundAt);
      At := 0;
      if Tape <> nil then
      begin
        Item.Remark('tape_path', Tape.Path);
        At := Tape.Position;
      end
      else
        Item.Remark('tape_path', '');
      Item.Int('tape_pos', At);
      if not Archive.Saving then
      begin
        if Item.IsNull('tape_path') then
          Tape := nil                             { it had been unloaded }
        else if Tape <> nil then
          Tape.Position := At;
      end;
      Archive.EndItem('drives', Item);
    end;
end;

function TTu45.BootTape: TTapeImage;
begin
  Result := FDrives[0].Tape;
  FControl := TC_PRESET;
end;

end.
