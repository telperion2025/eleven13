{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ RL11 controller with up to four RL01 or RL02 disks.

    174400 RLCS  <15:10> errors, <9:8> drive, <7> ready, <6> interrupt enable,
                 <5:4> address bits 17-16, <3:1> function, <0> drive ready
    174402 RLBA  memory address
    174404 RLDA  <15:7> cylinder, <6> head, <5:0> sector; or parameters of SEEK
                 and GET STATUS
    174406 RLMP  word count, two's complement; or results
    174410 RLBAE memory address <21:16>

  A command starts when RLCS is written with the ready bit clear. A SEEK is relative
  to where the heads are. A transfer takes one bus cycle for each word, needs the
  heads to be on the right track, and cannot go past the end of that track.

  Counterpart of pdp11/devices/rl11.py. }
unit Rl11;

{$mode objfpc}{$H+}

interface

uses SysUtils, Math, SystemClock, Bus, StateIO, DiskImages;

const
  RL11_BASE = &174400;
  RL11_DRIVES = 4;

type
  TRlDrive = record
    Image: TDiskImage;               { nil: no cartridge }
    Cylinder, Head: longint;
    SectorsRead, SectorsWritten: longint;
  end;
  PRlDrive = ^TRlDrive;

  TRl11 = class(TBusDevice)
  private
    FDma: TDmaHost;
    FDrives: array[0..RL11_DRIVES - 1] of TRlDrive;
    FRlcs, FRlba, FRlda, FRlbae: longint;
    FRlmp: array[0..2] of longint;   { reading RLMP moves the next word up }
    FWriting, FChecking: boolean;
    FBuffer: TBytes;
    FPosition: longint;              { words done in this sector }
    FRemaining: longint;             { words still to be done }
    FSeekTarget: longint;
    FUnit: longint;                  { drive of the last command }
    function Drive: PRlDrive;
    function Cylinders: longint;
    procedure SetResults(First, Second, Third: longint);
    procedure CopyAddressBits;
    procedure Go(Func: longint);
    procedure Seek;
    procedure GetStatus;
    procedure BeginTransfer(Func: longint);
    function SectorExists: boolean;
    procedure LoadSector;
    procedure SectorDone;
    procedure Complete;
    procedure Fail(ErrorBits: longint);
  protected
    procedure HandleEvent(Kind: TEventKind); override;
  public
    constructor Create(AClock: TSystemClock; ADma: TDmaHost; const Images: array of TDiskImage);
    procedure Reset; override;
    function ReadWord(Offset: longint): longint; override;
    procedure WriteWord(Offset, Value: longint); override;
    procedure Tick; override;
    procedure GetRequests(var Requests: TInterruptRequests); override;
    procedure State(Archive: TStateArchive); override;
    function Statistics: string; override;
    function MediaDescription: string; override;
    function BootImage: TDiskImage;
  end;

implementation

uses EmuErrors;

const
  RLCS  = &00;
  RLBA  = &02;
  RLDA  = &04;
  RLMP  = &06;
  RLBAE = &10;

  CS_DRIVE_READY = &000001;
  CS_FUNCTION    = &000016;
  CS_ADDRESS     = &000060;
  CS_IE          = &000100;
  CS_READY       = &000200;
  CS_DRIVE       = &001400;
  CS_INCOMPLETE  = &002000;
  CS_CHECK       = &004000;
  CS_LATE        = &010000;
  CS_NO_MEMORY   = &020000;
  CS_ERROR       = &100000;
  CS_NO_HEADER   = CS_INCOMPLETE or CS_LATE;
  CS_ALL_ERRORS  = &176000;
  CS_RW          = &001776;

  FN_NOP         = 0;
  FN_WRITE_CHECK = 1;
  FN_GET_STATUS  = 2;
  FN_SEEK        = 3;
  FN_READ_HEADER = 4;
  FN_WRITE       = 5;

  { RLDA for GET STATUS and SEEK }
  DA_GET_STATUS = &02;
  DA_OUTWARD    = &04;
  DA_CLEAR      = &10;
  DA_SEEK_HEAD  = &20;
  { and otherwise }
  DA_SECTOR = &77;
  DA_HEAD   = &100;

  { Drive status }
  ST_LOADED = &000035;        { heads loaded and locked on, brushes home }
  ST_HEAD   = &000100;
  ST_RL02   = &000200;

  VECTOR = &160;
  LEVEL  = 5;

  SECTOR_WORDS         = RL_SECTOR div 2;
  SEEK_CYLINDER_CYCLES = 256;

constructor TRl11.Create(AClock: TSystemClock; ADma: TDmaHost;
  const Images: array of TDiskImage);
var
  i: integer;
begin
  inherited Create(AClock, 'RL11', RL11_BASE, 10);
  FDma := ADma;
  if length(Images) > RL11_DRIVES then
    raise EUserError.CreateFmt('the RL11 takes at most %d drives', [RL11_DRIVES]);
  for i := 0 to high(Images) do
    FDrives[i].Image := Images[i];
  Reset;
end;

procedure TRl11.Reset;
begin
  FRlcs := CS_READY;
  FRlba := 0;
  FRlda := 0;
  SetResults(0, 0, 0);
  DmaRequest := false;
  FWriting := false;
  FChecking := false;
  FBuffer := nil;
  SetLength(FBuffer, RL_SECTOR);
  FPosition := 0;
  FRemaining := 0;
end;

{ The drive selected in RLCS, or the one that is busy with a command, whatever a program has
  written to RLCS since }
function TRl11.Drive: PRlDrive;
begin
  if (FRlcs and CS_READY = 0) or DmaRequest then
    Result := @FDrives[FUnit]
  else
    Result := @FDrives[(FRlcs and CS_DRIVE) shr 8];
end;

function TRl11.Cylinders: longint;
begin
  Result := 0;
  if Drive^.Image <> nil then
    Result := Drive^.Image.SectorCount div (RL_SURFACES * RL_SECTORS_PER_TRACK);
end;

procedure TRl11.SetResults(First, Second, Third: longint);
begin
  FRlmp[0] := First;
  FRlmp[1] := Second;
  FRlmp[2] := Third;
end;

{ Address bits 17-16 are in both RLCS and RLBAE. }
procedure TRl11.CopyAddressBits;
begin
  FRlcs := (FRlcs and not CS_ADDRESS) or (FRlbae and 3) shl 4;
end;

function TRl11.ReadWord(Offset: longint): longint;
begin
  case Offset of
    RLCS:
      begin
        CopyAddressBits;
        FRlcs := FRlcs and not CS_DRIVE_READY;
        if (FRlcs and CS_READY <> 0) and (Drive^.Image <> nil) and not DmaRequest then
          FRlcs := FRlcs or CS_DRIVE_READY;
        if FRlcs and CS_ALL_ERRORS <> 0 then
          FRlcs := FRlcs or CS_ERROR;
        Result := FRlcs;
      end;
    RLBA: Result := FRlba;
    RLDA: Result := FRlda;
    RLMP:
      begin
        Result := FRlmp[0];
        FRlmp[0] := FRlmp[1];
        FRlmp[1] := FRlmp[2];
      end;
  else
    Result := FRlbae;
  end;
end;

procedure TRl11.WriteWord(Offset, Value: longint);
begin
  case Offset of
    RLCS:
      begin
        FRlbae := (FRlbae and not 3) or (Value shr 4 and 3);
        FRlcs := (FRlcs and not CS_RW) or (Value and CS_RW);
        if Value and CS_READY <> 0 then
          exit;
        FRlcs := FRlcs and not CS_ALL_ERRORS;
        Go((FRlcs and CS_FUNCTION) shr 1);
      end;
    RLBA: FRlba := Value and &177776;
    RLDA: FRlda := Value;
    RLMP: SetResults(Value, Value, Value);
    RLBAE:
      begin
        FRlbae := Value and &77;
        CopyAddressBits;
      end;
  end;
end;

procedure TRl11.Go(Func: longint);
begin
  FUnit := (FRlcs and CS_DRIVE) shr 8;
  FRlcs := FRlcs and not CS_READY;
  DmaRequest := false;
  if Func = FN_GET_STATUS then
    GetStatus
  else if Func = FN_NOP then
    Complete
  else if Drive^.Image = nil then
  begin
    FRlcs := FRlcs or CS_INCOMPLETE;
    Complete;
  end
  else if Func = FN_SEEK then
    Seek
  else if Func = FN_READ_HEADER then
  begin
    { This is how drivers find out where the heads are. }
    SetResults(Drive^.Cylinder shl 7 or Drive^.Head shl 6, 0, 0);
    Complete;
  end
  else
    BeginTransfer(Func);
end;

procedure TRl11.Seek;
var
  Distance: longint;
begin
  Distance := FRlda shr 7;
  with Drive^ do
  begin
    if FRlda and DA_OUTWARD <> 0 then
      FSeekTarget := Min(Cylinder + Distance, Cylinders - 1)
    else
      FSeekTarget := Max(Cylinder - Distance, 0);
    Head := (FRlda and DA_SEEK_HEAD) shr 4;
    Distance := Max(abs(FSeekTarget - Cylinder), 1);
  end;
  FClock.Schedule(Distance * SEEK_CYLINDER_CYCLES, self, evSeekDone);
end;

procedure TRl11.HandleEvent(Kind: TEventKind);
begin
  FDrives[FUnit].Cylinder := FSeekTarget;
  Complete;
end;

procedure TRl11.GetStatus;
var
  Status: longint;
begin
  if FRlda and DA_GET_STATUS = 0 then
  begin
    Fail(CS_INCOMPLETE);
    exit;
  end;
  if FRlda and DA_CLEAR <> 0 then
    FRlcs := FRlcs and not CS_ALL_ERRORS;
  Status := 0;
  if Drive^.Image <> nil then
    Status := ST_LOADED;
  if Drive^.Head <> 0 then
    Status := Status or ST_HEAD;
  if Cylinders > 256 then
    Status := Status or ST_RL02;
  SetResults(Status, Status, Status);
  Complete;
end;

procedure TRl11.BeginTransfer(Func: longint);
var
  Cylinder: longint;
begin
  Cylinder := FRlda shr 7;
  if (Cylinder <> Drive^.Cylinder) or not SectorExists then
  begin
    Fail(CS_NO_HEADER);
    exit;
  end;
  Drive^.Head := (FRlda and DA_HEAD) shr 6;
  FWriting := Func = FN_WRITE;
  FChecking := Func = FN_WRITE_CHECK;
  FRemaining := &200000 - FRlmp[0];
  LoadSector;
  DmaRequest := true;
end;

{ Number of the addressed sector in the image }
function DiskAddress(Da: longint): longint;
begin
  Result := (Da shr 6) * RL_SECTORS_PER_TRACK + Da and DA_SECTOR;
end;

{ Is there a sector at the address in RLDA? A program can change it during a transfer. }
function TRl11.SectorExists: boolean;
begin
  Result := (FRlda and DA_SECTOR < RL_SECTORS_PER_TRACK) and (FRlda shr 7 < Cylinders);
end;

{ The end of a partly written sector gets zeros. }
procedure TRl11.LoadSector;
begin
  if FWriting then
    FillChar(FBuffer[0], length(FBuffer), 0)
  else
  begin
    inc(Drive^.SectorsRead);
    FBuffer := Drive^.Image.ReadSector(DiskAddress(FRlda));
  end;
  FPosition := 0;
end;

procedure TRl11.Fail(ErrorBits: longint);
begin
  DmaRequest := false;
  FRlcs := FRlcs or CS_ERROR or ErrorBits;
  Complete;
end;

procedure TRl11.Complete;
begin
  FRlcs := FRlcs or CS_READY;
  Rearm(VECTOR);
end;

procedure TRl11.Tick;
var
  Address: longint;
begin
  Address := (FRlcs and CS_ADDRESS) shl 12 or FRlba;
  try
    if FWriting then
      PWord(FBuffer)[FPosition] := FDma.ReadWord(Address)
    else if not FChecking then
      FDma.WriteWord(Address, PWord(FBuffer)[FPosition])
    else if FDma.ReadWord(Address) <> PWord(FBuffer)[FPosition] then
      FRlcs := FRlcs or CS_ERROR or CS_CHECK;
  except
    on EBusAbort do
    begin
      FRlmp[0] := (FRlmp[0] + FPosition) and &177777;
      Fail(CS_NO_MEMORY);
      exit;
    end;
  end;
  FRlba := (FRlba + 2) and &177777;
  if FRlba = 0 then
  begin
    FRlbae := (FRlbae + 1) and &77;
    CopyAddressBits;
  end;
  inc(FPosition);
  dec(FRemaining);
  if (FRemaining = 0) or (FPosition >= SECTOR_WORDS) then
    SectorDone;
end;

procedure TRl11.SectorDone;
begin
  if FWriting then
  begin
    if not SectorExists then
    begin
      Fail(CS_NO_HEADER);
      exit;
    end;
    inc(Drive^.SectorsWritten);
    Drive^.Image.WriteSector(DiskAddress(FRlda), FBuffer);
  end;
  FRlmp[0] := (FRlmp[0] + FPosition) and &177777;
  FRlda := (FRlda + 1) and &177777;           { sector 40 is past the end of the track }
  if FRemaining = 0 then
  begin
    DmaRequest := false;
    Complete;
  end
  else if not SectorExists then
    Fail(CS_NO_HEADER)
  else
    LoadSector;
end;

procedure TRl11.GetRequests(var Requests: TInterruptRequests);
begin
  if FRlcs and (CS_READY or CS_IE) = CS_READY or CS_IE then
    Requests.Add(VECTOR, LEVEL);
end;

procedure TRl11.State(Archive: TStateArchive);
var
  Active: boolean;
  Item: TStateArchive;
  i: integer;
begin
  Archive.Int('base', Base);
  Archive.Int('rlcs', FRlcs);
  Archive.Int('rlba', FRlba);
  Archive.Int('rlda', FRlda);
  Archive.Int('rlmp', FRlmp[0]);
  Archive.Int('rlmp1', FRlmp[1]);
  Archive.Int('rlmp2', FRlmp[2]);
  Archive.Int('rlbae', FRlbae);
  Active := DmaRequest;
  Archive.Bool('active', Active);
  DmaRequest := Active;
  Archive.Bool('writing', FWriting);
  Archive.Bool('wchk', FChecking);
  Archive.Int('buf_pos', FPosition);
  Archive.Int('remaining', FRemaining);
  Archive.Hex('buffer', FBuffer);
  Archive.Int('seek_target', FSeekTarget);
  Archive.Int('unit', FUnit);
  for i := 0 to high(FDrives) do
    with FDrives[i] do
    begin
      Item := Archive.BeginItem('drives', i);
      Item.Int('cylinder', Cylinder);
      Item.Int('head', Head);
      Item.Int('sectors_read', SectorsRead);
      Item.Int('sectors_written', SectorsWritten);
      if Image <> nil then
        Item.Remark('image_path', Image.Path)
      else
        Item.Remark('image_path', '');
      Archive.EndItem('drives', Item);
    end;
end;

function TRl11.Statistics: string;
begin
  Result := Format('sectors_read=%d sectors_written=%d',
    [Drive^.SectorsRead, Drive^.SectorsWritten]);
end;

function TRl11.MediaDescription: string;
begin
  Result := '';
  if Drive^.Image <> nil then
    Result := Drive^.Image.Description;
end;

function TRl11.BootImage: TDiskImage;
begin
  Result := FDrives[0].Image;
end;

end.
