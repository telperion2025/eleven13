{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ RK11 controller with up to eight RK05 cartridge disks.

    177400 RKDS  drive status
    177402 RKER  errors
    177404 RKCS  <15> error, <14> hard error, <13> search complete, <11> inhibit
                 address increment, <7> ready, <6> interrupt enable, <5:4> address
                 bits 17-16, <3:1> function, <0> go
    177406 RKWC  word count, two's complement
    177410 RKBA  memory address
    177412 RKDA  <15:13> drive, <12:5> cylinder, <4> surface, <3:0> sector

  A transfer takes one bus cycle for each word. SEEK and DRIVE RESET only start the
  heads moving: the controller is ready again at once, and there is a second
  interrupt when they arrive. READ CHECK always succeeds.

  Counterpart of pdp11/devices/rk11_rk05.py. }
unit Rk11;

{$mode objfpc}{$H+}

interface

uses SysUtils, SystemClock, Bus, StateIO, DiskImages;

const
  RK11_BASE = &177400;
  RK11_DRIVES = 8;

type
  TRk05Drive = record
    Image: TDiskImage;               { nil: no cartridge }
    Cylinder: longint;
    SeekEnd: int64;                  { when the heads arrive, or NO_TIME }
    Locked: boolean;                 { by the WRITE LOCK function }
    SectorsRead, SectorsWritten: longint;
  end;

  TRk11 = class(TBusDevice)
  private
    FDma: TDmaHost;
    FDrives: array[0..RK11_DRIVES - 1] of TRk05Drive;
    FRker, FRkcs, FRkwc, FRkba, FRkda: longint;
    FWriting, FChecking: boolean;
    FBuffer: TBytes;
    FPosition: longint;              { words done in this sector }
    FRemaining: longint;             { words still to be done }
    FUnit: longint;                  { drive of the last command }
    FArrived: longint;               { drives whose heads arrived, one bit each }
    FControllerEvent: boolean;       { interrupt because of the controller itself }
    FInterruptingDrive: longint;
    function Selected: longint; inline;
    function DiskAddress: longint;
    function DriveStatus: longint;
    procedure Go(Func: longint);
    procedure Seek(Target: longint);
    procedure LoadSector;
    procedure SectorDone;
    procedure Complete;
    procedure Fail(ErrorBit: longint);
  protected
    procedure HandleEvent(Kind: TEventKind); override;
  public
    constructor Create(AClock: TSystemClock; ADma: TDmaHost; const Images: array of TDiskImage);
    procedure Reset; override;
    function ReadWord(Offset: longint): longint; override;
    procedure WriteWord(Offset, Value: longint); override;
    procedure Tick; override;
    procedure GetRequests(var Requests: TInterruptRequests); override;
    procedure Acknowledge(Vector: longint); override;
    procedure State(Archive: TStateArchive); override;
    function Statistics: string; override;
    function MediaDescription: string; override;
    function BootImage: TDiskImage;
  end;

implementation

uses EmuErrors;

const
  RKDS = &00;
  RKER = &02;
  RKCS = &04;
  RKWC = &06;
  RKBA = &10;
  RKDA = &12;

  CS_ERROR    = &100000;
  CS_HARD     = &040000;
  CS_SEARCHED = &020000;
  CS_INHIBIT  = &004000;
  CS_READY    = &000200;
  CS_IE       = &000100;
  CS_ADDRESS  = &000060;
  CS_FUNCTION = &000016;
  CS_GO       = &000001;
  CS_RW       = CS_INHIBIT or CS_IE or CS_ADDRESS or CS_FUNCTION;

  FN_RESET       = 0;
  FN_WRITE       = 1;
  FN_WRITE_CHECK = 3;
  FN_SEEK        = 4;
  FN_READ_CHECK  = 5;
  FN_DRIVE_RESET = 6;
  FN_WRITE_LOCK  = 7;

  ER_WRITE_CHECK = &000001;
  ER_NO_SECTOR   = &000040;
  ER_NO_CYLINDER = &000100;
  ER_NO_DISK     = &000200;
  ER_NO_MEMORY   = &002000;
  ER_LOCKED      = &020000;
  ER_DRIVE       = &100000;     { it was still seeking }
  ER_HARD        = &177740;

  DS_LOCKED = &000040;
  DS_ACCESS = &000100;          { the heads stand still }
  DS_READY  = &000700;
  DS_RK05   = &004000;

  DA_DRIVE    = &160000;
  DA_CYLINDER = &017740;
  DA_SURFACE  = &000020;
  DA_SECTOR   = &000017;

  VECTOR = &220;
  LEVEL  = 5;

  SECTOR_WORDS        = RK05_SECTOR div 2;
  SEEK_CYCLES         = 5000;
  SEEK_CYLINDER_CYCLES = 800;

constructor TRk11.Create(AClock: TSystemClock; ADma: TDmaHost;
  const Images: array of TDiskImage);
var
  i: integer;
begin
  inherited Create(AClock, 'RK11', RK11_BASE, 16);
  FDma := ADma;
  if length(Images) > RK11_DRIVES then
    raise EUserError.CreateFmt('the RK11 takes at most %d drives', [RK11_DRIVES]);
  for i := 0 to high(FDrives) do
  begin
    if i <= high(Images) then
      FDrives[i].Image := Images[i];
    FDrives[i].SeekEnd := NO_TIME;
  end;
  Reset;
end;

{ Seeks go on during a RESET. }
procedure TRk11.Reset;
begin
  FRkcs := CS_READY;
  FRker := 0;
  FRkwc := 0;
  FRkba := 0;
  FRkda := 0;
  DmaRequest := false;
  FWriting := false;
  FChecking := false;
  FBuffer := nil;
  SetLength(FBuffer, RK05_SECTOR);
  FPosition := 0;
  FRemaining := 0;
  FArrived := 0;
  FControllerEvent := false;
end;

function TRk11.Selected: longint;
begin
  Result := FRkda shr 13;
end;

{ Number of the addressed sector in the image }
function TRk11.DiskAddress: longint;
begin
  Result := ((FRkda and DA_CYLINDER) shr 5 * RK05_SURFACES + (FRkda and DA_SURFACE) shr 4)
    * RK05_SECTORS_PER_TRACK + FRkda and DA_SECTOR;
end;

function TRk11.DriveStatus: longint;
begin
  Result := DS_RK05 or FInterruptingDrive shl 13;
  with FDrives[Selected] do
    if Image <> nil then
    begin
      Result := Result or DS_READY;
      if Locked then
        Result := Result or DS_LOCKED;
      if SeekEnd <> NO_TIME then
        Result := Result and not DS_ACCESS;
    end;
end;

function TRk11.ReadWord(Offset: longint): longint;
begin
  case Offset of
    RKDS: Result := DriveStatus;
    RKER: Result := FRker;
    RKCS: Result := FRkcs;
    RKWC: Result := FRkwc;
    RKBA: Result := FRkba;
    RKDA: Result := FRkda;
  else
    Result := 0;
  end;
end;

procedure TRk11.WriteWord(Offset, Value: longint);
begin
  case Offset of
    RKWC: FRkwc := Value;
    RKBA: FRkba := Value;
    RKDA:
      if FRkcs and CS_READY <> 0 then
        FRkda := Value;
    RKCS:
      begin
        if Value and CS_IE = 0 then
        begin
          FArrived := 0;
          FControllerEvent := false;
        end
        else if FRkcs and (CS_READY or CS_IE) = CS_READY then
          FControllerEvent := true;            { enabled while ready: interrupt now }
        FRkcs := (FRkcs and not CS_RW) or (Value and CS_RW);
        if (Value and CS_GO <> 0) and (FRkcs and CS_READY <> 0) then
        begin
          FRkcs := FRkcs and not (CS_READY or CS_ERROR or CS_HARD or CS_SEARCHED);
          FControllerEvent := false;
          FRker := FRker and ER_HARD;
          Go((Value and CS_FUNCTION) shr 1);
        end;
      end;
  end;
end;

procedure TRk11.Go(Func: longint);
begin
  DmaRequest := false;
  if Func = FN_RESET then
  begin
    Reset;
    exit;
  end;
  FUnit := Selected;
  with FDrives[FUnit] do
    if Image = nil then
      Fail(ER_NO_DISK)
    else if SeekEnd <> NO_TIME then
      Fail(ER_DRIVE)
    else if Func = FN_WRITE_LOCK then
    begin
      Locked := true;
      Complete;
    end
    else if Func = FN_DRIVE_RESET then
    begin
      Locked := false;
      Seek(0);
    end
    else if FRkda and DA_SECTOR >= RK05_SECTORS_PER_TRACK then
      Fail(ER_NO_SECTOR)
    else if (FRkda and DA_CYLINDER) shr 5 >= RK05_CYLINDERS then
      Fail(ER_NO_CYLINDER)
    else if Func = FN_SEEK then
      Seek((FRkda and DA_CYLINDER) shr 5)
    else if (Func = FN_WRITE) and Locked then
      Fail(ER_LOCKED)
    else if Func = FN_READ_CHECK then
      Complete
    else
    begin
      FWriting := Func = FN_WRITE;
      FChecking := Func = FN_WRITE_CHECK;
      FRemaining := &200000 - FRkwc;
      LoadSector;
      DmaRequest := true;
    end;
end;

procedure TRk11.Seek(Target: longint);
var
  Delay: int64;
begin
  with FDrives[FUnit] do
  begin
    Delay := SEEK_CYCLES + abs(Target - Cylinder) * SEEK_CYLINDER_CYCLES;
    Cylinder := Target;
    SeekEnd := FClock.Cycle + Delay;
  end;
  FClock.Schedule(Delay, self, evSeekDone);
  Complete;
end;

{ The heads of some drive have arrived. }
procedure TRk11.HandleEvent(Kind: TEventKind);
var
  i: integer;
begin
  for i := 0 to high(FDrives) do
    with FDrives[i] do
      if (SeekEnd <> NO_TIME) and (SeekEnd <= FClock.Cycle) then
      begin
        SeekEnd := NO_TIME;
        FRkcs := FRkcs or CS_SEARCHED;
        if FRkcs and CS_IE <> 0 then
          FArrived := FArrived or 1 shl i;
      end;
end;

{ Fill the buffer: with the sector to read, or with zeros, which is what the end of a
  partly written sector gets. }
procedure TRk11.LoadSector;
begin
  if FWriting then
    FillChar(FBuffer[0], length(FBuffer), 0)
  else
    with FDrives[Selected] do
    begin
      inc(SectorsRead);
      FBuffer := Image.ReadSector(DiskAddress);
    end;
  FPosition := 0;
end;

procedure TRk11.Complete;
begin
  FRkcs := FRkcs or CS_READY;
  FControllerEvent := FRkcs and CS_IE <> 0;
end;

procedure TRk11.Fail(ErrorBit: longint);
begin
  FRker := FRker or ErrorBit;
  DmaRequest := false;
  FRkcs := FRkcs or CS_ERROR;
  if ErrorBit and ER_HARD <> 0 then
    FRkcs := FRkcs or CS_HARD;
  Complete;
end;

procedure TRk11.Tick;
var
  Address: longint;
begin
  Address := (FRkcs and CS_ADDRESS) shl 12 or FRkba;
  try
    if FWriting then
      PWord(FBuffer)[FPosition] := FDma.ReadWord(Address)
    else if not FChecking then
      FDma.WriteWord(Address, PWord(FBuffer)[FPosition])
    else if FDma.ReadWord(Address) <> PWord(FBuffer)[FPosition] then
    begin
      Fail(ER_WRITE_CHECK);
      exit;
    end;
  except
    on EBusAbort do
    begin
      Fail(ER_NO_MEMORY);
      exit;
    end;
  end;
  if FRkcs and CS_INHIBIT = 0 then
  begin
    inc(Address, 2);
    FRkba := Address and &177777;
    FRkcs := (FRkcs and not CS_ADDRESS) or (Address shr 12 and CS_ADDRESS);
  end;
  FRkwc := (FRkwc + 1) and &177777;
  inc(FPosition);
  dec(FRemaining);
  if (FRemaining = 0) or (FPosition >= SECTOR_WORDS) then
    SectorDone;
end;

procedure TRk11.SectorDone;
var
  Cylinder, Surface, Sector: longint;
begin
  if FWriting then
    with FDrives[Selected] do
    begin
      inc(SectorsWritten);
      Image.WriteSector(DiskAddress, FBuffer);
    end;
  { Address the next sector. }
  Cylinder := (FRkda and DA_CYLINDER) shr 5;
  Surface := (FRkda and DA_SURFACE) shr 4;
  Sector := FRkda and DA_SECTOR + 1;
  if Sector >= RK05_SECTORS_PER_TRACK then
  begin
    Sector := 0;
    inc(Surface);
    if Surface >= RK05_SURFACES then
    begin
      Surface := 0;
      inc(Cylinder);
    end;
  end;
  FRkda := FRkda and DA_DRIVE or Cylinder shl 5 or Surface shl 4 or Sector;
  if FRemaining = 0 then
  begin
    DmaRequest := false;
    Complete;
  end
  else if Cylinder >= RK05_CYLINDERS then
    Fail(ER_NO_CYLINDER)                       { ran off the end of the disk }
  else
    LoadSector;
end;

procedure TRk11.GetRequests(var Requests: TInterruptRequests);
begin
  if FControllerEvent or (FArrived <> 0) then
    Requests.Add(VECTOR, LEVEL);
end;

{ Each event interrupts once: the controller's first, then the drives that finished
  seeking, the lowest number first. }
procedure TRk11.Acknowledge(Vector: longint);
begin
  if FControllerEvent then
  begin
    FControllerEvent := false;
    FInterruptingDrive := FUnit;
  end
  else if FArrived <> 0 then
  begin
    FInterruptingDrive := BsfDWord(FArrived);
    FArrived := FArrived and (FArrived - 1);
  end;
end;

procedure TRk11.State(Archive: TStateArchive);
var
  Active: boolean;
  Item: TStateArchive;
  i: integer;
begin
  Archive.Int('base', Base);
  Archive.Int('rker', FRker);
  Archive.Int('rkcs', FRkcs);
  Archive.Int('rkwc', FRkwc);
  Archive.Int('rkba', FRkba);
  Archive.Int('rkda', FRkda);
  Active := DmaRequest;
  Archive.Bool('active', Active);
  DmaRequest := Active;
  Archive.Bool('writing', FWriting);
  Archive.Bool('checking', FChecking);
  Archive.Int('buf_pos', FPosition);
  Archive.Int('remaining', FRemaining);
  Archive.Hex('buffer', FBuffer);
  Archive.Int('unit', FUnit);
  Archive.Int('arrived', FArrived);
  Archive.Bool('controller_event', FControllerEvent);
  Archive.Int('interrupting_drive', FInterruptingDrive);
  for i := 0 to high(FDrives) do
    with FDrives[i] do
    begin
      Item := Archive.BeginItem('drives', i);
      Item.Int('cylinder', Cylinder);
      Item.OptTime('seek_end', SeekEnd);
      Item.Bool('locked', Locked);
      Item.Int('sectors_read', SectorsRead);
      Item.Int('sectors_written', SectorsWritten);
      if Image <> nil then
        Item.Remark('image_path', Image.Path)
      else
        Item.Remark('image_path', '');
      Archive.EndItem('drives', Item);
    end;
end;

function TRk11.Statistics: string;
begin
  with FDrives[Selected] do
    Result := Format('sectors_read=%d sectors_written=%d', [SectorsRead, SectorsWritten]);
end;

function TRk11.MediaDescription: string;
begin
  Result := '';
  if FDrives[Selected].Image <> nil then
    Result := FDrives[Selected].Image.Description;
end;

function TRk11.BootImage: TDiskImage;
begin
  Result := FDrives[0].Image;
end;

end.
