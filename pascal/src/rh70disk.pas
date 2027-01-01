{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ RP04, RP06, RP07, RM03 and RM05 disks on the 11/70's RH70 controller at 176700.

  Registers of each drive:
    +6  RPDA  <13:8> track, <5:0> sector
    +12 RPDS  status                    +14 RPER1 errors
    +20 RPLA  sector under the heads    +24 RPMR  maintenance
    +26 RPDT  drive type                +30 RPSN  serial number
    +32 RPOF  offset                    +34 RPDC  cylinder
    +36 RPCC  where the heads are; on RM drives and the RP07, a holding register

  Drives position their heads by themselves, several at a time, and ask for attention
  when they have arrived. For a data transfer the drive moves its heads first.

  There are always eight drives, some of them without a pack. Looking for a missing
  drive would set an error in RHCS2 that interrupts the next seek, and RSX-11D then
  loses its first disk requests.

  Not modelled: write protection, ECC, sector headers.

  Counterpart of pdp11/devices/rh70_rp.py. }
unit Rh70Disk;

{$mode objfpc}{$H+}

interface

uses SysUtils, SystemClock, Bus, StateIO, DiskImages, Rh70;

const
  RH70_BASE = &176700;
  RH70_DRIVES = 8;

type
  TRpDrive = class
  private
    FFunction: longint;
    FDa, FDc, FOffset, FMaintenance, FHolding, FEr1: longint;
    FCylinder: longint;              { where the heads are }
    FVolumeValid, FOffsetMode, FLastSector, FAttention, FTransferring: boolean;
    FBusyUntil: int64;               { when the heads arrive, or NO_TIME }
    function Busy: boolean;
    function Status: longint;
    function Track: longint;
    function Sector: longint;
    function AddressValid(Cylinder: longint): boolean;
    function DiskAddress: longint;
    procedure NextSector;
    function SeekCycles(Target: longint): longint;
    function ReadRegister(Reg, Number: longint): longint;
    procedure WriteRegister(Reg, Value: longint);
    procedure SetError(Bit: longint);
    procedure Reset;
    procedure State(Archive: TStateArchive);
  public
    Image: TDiskImage;               { nil: no pack }
    Kind: integer;                   { index into RpGeometries }
    SectorsRead, SectorsWritten: longint;
    constructor Create(AImage: TDiskImage);
  end;

  TRh70 = class(TMassbusController)
  private
    FDrives: array[0..RH70_DRIVES - 1] of TRpDrive;
    FUnit: longint;                  { drive that is transferring }
    function Selected: TRpDrive; inline;
    function MoveHeads(Drive: TRpDrive; Func: longint): boolean;
    procedure LoadSector(Drive: TRpDrive);
    procedure EndTransfer;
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
    constructor Create(AClock: TSystemClock; ADma: TDmaHost; const Images: array of TDiskImage);
    procedure State(Archive: TStateArchive); override;
    { The boot PROM acknowledges the pack in drive 0 before it reads from it. }
    function BootImage: TDiskImage;
  end;

implementation

uses EmuErrors;

const
  RPDA  = &06;
  RPDS  = &12;
  RPER1 = &14;
  RPLA  = &20;
  RPMR  = &24;
  RPDT  = &26;
  RPSN  = &30;
  RPOF  = &32;
  RPDC  = &34;
  RPCC  = &36;
  RHBAE = &50;
  WINDOW = &54;

  DS_OFFSET       = &000001;
  DS_VOLUME_VALID = &000100;
  DS_READY        = &000200;
  DS_PRESENT      = &000400;
  DS_LAST_SECTOR  = &002000;

  ER_FUNCTION  = &000001;     { illegal function }
  ER_REGISTER  = &000004;     { register written while the drive was busy }
  ER_OVERRUN   = &001000;     { ran off the end of the pack }
  ER_ADDRESS   = &002000;
  ER_NO_PACK   = &040000;

  FN_NOP          = &00;
  FN_UNLOAD       = &01;
  FN_SEEK         = &02;
  FN_RECALIBRATE  = &03;
  FN_DRIVE_CLEAR  = &04;
  FN_RELEASE      = &05;
  FN_OFFSET       = &06;
  FN_RETURN       = &07;      { to the centre of the track }
  FN_PRESET       = &10;
  FN_PACK_ACK     = &11;
  FN_SEARCH       = &14;
  FN_WRITE_CHECK  = &24;
  FN_WRITE        = &30;
  FN_WRITE_HEADER = &31;
  FN_READ         = &34;
  FN_READ_HEADER  = &35;

  Transfers = [FN_WRITE_CHECK, FN_WRITE, FN_WRITE_HEADER, FN_READ, FN_READ_HEADER];
  Moves = [FN_SEEK, FN_SEARCH, FN_RECALIBRATE, FN_UNLOAD, FN_OFFSET, FN_RETURN];

  { By geometry }
  TypeCodes: array[0..4] of longint = (&020024, &020020, &020022, &020027, &020042);
  HasRpRegisters: array[0..4] of boolean = (false, true, true, false, false);

  VECTOR_RP = &254;

  { An RP06 needs 7 ms to the next cylinder, and 53 ms across the pack. }
  SEEK_CYCLES          = 7000;
  SEEK_CYLINDER_CYCLES = 56;
  SEARCH_CYCLES        = 100;

{ -- TRpDrive ---------------------------------------------------------------------------- }

constructor TRpDrive.Create(AImage: TDiskImage);
begin
  Image := AImage;
  Kind := RP06_INDEX;
  if Image <> nil then
    Kind := FindRpGeometry(Image.SectorCount);
  FBusyUntil := NO_TIME;
end;

{ The pack stays acknowledged. }
procedure TRpDrive.Reset;
begin
  FFunction := 0;
  FDa := 0;
  FDc := 0;
  FOffset := 0;
  FMaintenance := 0;
  FHolding := 0;
  FEr1 := 0;
  FCylinder := 0;
  FOffsetMode := false;
  FLastSector := false;
  FAttention := false;
  FTransferring := false;
  FBusyUntil := NO_TIME;
end;

function TRpDrive.Busy: boolean;
begin
  Result := FTransferring or (FBusyUntil <> NO_TIME);
end;

function TRpDrive.Status: longint;
begin
  Result := DS_PRESENT;
  if Image <> nil then
  begin
    Result := Result or DS_ONLINE;
    if FVolumeValid then
      Result := Result or DS_VOLUME_VALID;
    if not Busy then
      Result := Result or DS_READY;
  end;
  if (FBusyUntil <> NO_TIME) and not FTransferring then
    Result := Result or DS_MOVING;
  if FEr1 <> 0 then
    Result := Result or DS_ERROR;
  if FAttention then
    Result := Result or DS_ATTENTION;
  if FOffsetMode then
    Result := Result or DS_OFFSET;
  if FLastSector then
    Result := Result or DS_LAST_SECTOR;
end;

procedure TRpDrive.SetError(Bit: longint);
begin
  FEr1 := FEr1 or Bit;
  FAttention := true;
end;

function TRpDrive.Track: longint;
begin
  Result := FDa shr 8 and &77;
end;

function TRpDrive.Sector: longint;
begin
  Result := FDa and &77;
end;

function TRpDrive.AddressValid(Cylinder: longint): boolean;
begin
  Result := (Cylinder < RpGeometries[Kind].Cylinders) and (Track < RpGeometries[Kind].Surfaces)
    and (Sector < RpGeometries[Kind].Sectors);
end;

function TRpDrive.DiskAddress: longint;
begin
  Result := (FDc * RpGeometries[Kind].Surfaces + Track) * RpGeometries[Kind].Sectors + Sector;
end;

procedure TRpDrive.NextSector;
var
  NewTrack, NewSector: longint;
begin
  NewTrack := Track;
  NewSector := Sector + 1;
  if NewSector >= RpGeometries[Kind].Sectors then
  begin
    NewSector := 0;
    inc(NewTrack);
    if NewTrack >= RpGeometries[Kind].Surfaces then
    begin
      NewTrack := 0;
      FDc := (FDc + 1) and &1777;
      if FDc >= RpGeometries[Kind].Cylinders then
        FLastSector := true
      else
        FCylinder := FDc;
    end;
  end;
  FDa := NewTrack shl 8 or NewSector;
end;

{ Nothing moves when the heads are already there. RSX-11D depends on that: it gives the
  drive another command soon after such a seek. }
function TRpDrive.SeekCycles(Target: longint): longint;
begin
  Result := 0;
  if Target <> FCylinder then
    Result := SEEK_CYCLES + abs(Target - FCylinder) * SEEK_CYLINDER_CYCLES;
end;

function TRpDrive.ReadRegister(Reg, Number: longint): longint;
begin
  case Reg of
    RPDA: Result := FDa;
    RPDS: Result := Status;
    RPER1: Result := FEr1;
    RPMR: Result := FMaintenance;
    RPDT: Result := TypeCodes[Kind];
    RPSN: Result := &20 or (Number + 1);
    RPOF: Result := FOffset;
    RPDC: Result := FDc;
    RPCC:
      if HasRpRegisters[Kind] then
        Result := FCylinder
      else
        Result := FHolding xor &177777;
  else
    Result := 0;
  end;
end;

procedure TRpDrive.WriteRegister(Reg, Value: longint);
begin
  FHolding := Value;
  case Reg of
    RPDA: FDa := Value and &037477;
    RPDC: FDc := Value and &001777;
    RPOF: FOffset := Value and &016377;
    RPMR: FMaintenance := Value;
  end;
end;

procedure TRpDrive.State(Archive: TStateArchive);
begin
  Archive.Int('function', FFunction);
  Archive.Int('da', FDa);
  Archive.Int('dc', FDc);
  Archive.Int('offset', FOffset);
  Archive.Int('maintenance', FMaintenance);
  Archive.Int('holding', FHolding);
  Archive.Int('er1', FEr1);
  Archive.Int('cylinder', FCylinder);
  Archive.Bool('volume_valid', FVolumeValid);
  Archive.Bool('offset_mode', FOffsetMode);
  Archive.Bool('last_sector', FLastSector);
  Archive.Bool('attention', FAttention);
  Archive.OptTime('busy_until', FBusyUntil);
  Archive.Int('sectors_read', SectorsRead);
  Archive.Int('sectors_written', SectorsWritten);
  Archive.Bool('transferring', FTransferring);
  if Image <> nil then
    Archive.Remark('image_path', Image.Path)
  else
    Archive.Remark('image_path', '');
end;

{ -- TRh70 ------------------------------------------------------------------------------- }

constructor TRh70.Create(AClock: TSystemClock; ADma: TDmaHost;
  const Images: array of TDiskImage);
var
  i: integer;
begin
  if length(Images) > RH70_DRIVES then
    raise EUserError.CreateFmt('the RH70 takes at most %d drives', [RH70_DRIVES]);
  for i := 0 to high(FDrives) do
    if i <= high(Images) then
      FDrives[i] := TRpDrive.Create(Images[i])
    else
      FDrives[i] := TRpDrive.Create(nil);
  inherited Create(AClock, ADma, 'RH70', RH70_BASE, WINDOW, VECTOR_RP, RHBAE);
end;

procedure TRh70.ResetDrives;
var
  i: integer;
begin
  FUnit := 0;
  for i := 0 to high(FDrives) do
    FDrives[i].Reset;
end;

function TRh70.Selected: TRpDrive;
begin
  Result := FDrives[FCs2 and CS2_UNIT];
end;

function TRh70.UnitExists(Number: longint): boolean;
begin
  Result := true;
end;

function TRh70.AttentionSummary: longint;
var
  i: integer;
begin
  Result := 0;
  for i := 0 to high(FDrives) do
    if FDrives[i].FAttention then
      Result := Result or 1 shl i;
end;

procedure TRh70.ClearAttention(Mask: longint);
var
  i: integer;
begin
  for i := 0 to high(FDrives) do
    if Mask shr i and 1 <> 0 then
      FDrives[i].FAttention := false;
end;

function TRh70.DriveCs1: longint;
begin
  Result := Selected.FFunction shl 1;
end;

function TRh70.ReadDrive(Reg: longint): longint;
begin
  if Reg = RPLA then                 { the disk turns: some sector is under the heads }
    Result := (FClock.Cycle div SEARCH_CYCLES mod RpGeometries[Selected.Kind].Sectors) shl 6
  else
    Result := Selected.ReadRegister(Reg, FCs2 and CS2_UNIT);
end;

procedure TRh70.WriteDrive(Reg, Value: longint);
begin
  if Selected.Busy then
    Selected.SetError(ER_REGISTER)
  else
    Selected.WriteRegister(Reg, Value);
end;

function TRh70.Command(Func: longint; Go: boolean): boolean;
var
  Drive: TRpDrive;
begin
  Drive := Selected;
  Result := false;
  if Drive.Busy then
  begin
    Drive.SetError(ER_REGISTER);
    exit;
  end;
  Drive.FFunction := Func;
  if not Go then
    exit;
  if Func in Transfers then
    FUnit := FCs2 and CS2_UNIT;
  Drive.FAttention := false;
  if (Drive.FEr1 <> 0) and (Func <> FN_DRIVE_CLEAR) then
  begin
    Drive.SetError(ER_FUNCTION);
    exit;
  end;
  if Func in Transfers + Moves then
    exit(MoveHeads(Drive, Func));
  Result := true;
  case Func of
    FN_NOP, FN_RELEASE: ;
    FN_DRIVE_CLEAR: Drive.FEr1 := 0;
    FN_PRESET, FN_PACK_ACK:
      begin
        if Func = FN_PRESET then
        begin
          Drive.FDc := 0;
          Drive.FDa := 0;
          Drive.FOffset := 0;
        end;
        Drive.FVolumeValid := Drive.Image <> nil;
      end;
  else
    Drive.SetError(ER_FUNCTION);
    Result := false;
  end;
end;

{ Start the head movement that a command needs. False: the drive refuses. }
function TRh70.MoveHeads(Drive: TRpDrive; Func: longint): boolean;
var
  Target, Delay: longint;
begin
  Result := false;
  case Func of
    FN_OFFSET, FN_RETURN: Target := Drive.FCylinder;
    FN_RECALIBRATE, FN_UNLOAD: Target := 0;
  else
    Target := Drive.FDc;
  end;
  if Drive.Image = nil then
    Drive.SetError(ER_NO_PACK)
  else if not (Func in [FN_OFFSET, FN_RETURN]) and not Drive.AddressValid(Target) then
    Drive.SetError(ER_ADDRESS)
  else
  begin
    Drive.FLastSector := false;
    Drive.FTransferring := Func in Transfers;
    Delay := SEARCH_CYCLES + Drive.SeekCycles(Target);
    Drive.FCylinder := Target;
    Drive.FBusyUntil := FClock.Cycle + Delay;
    FClock.Schedule(Delay, self, evHeadsArrived);
    Result := true;
  end;
end;

{ Some drive has finished moving its heads. }
procedure TRh70.HandleEvent(Kind: TEventKind);
var
  Drive: TRpDrive;
begin
  for Drive in FDrives do
    if (Drive.FBusyUntil <> NO_TIME) and (Drive.FBusyUntil <= FClock.Cycle) then
    begin
      Drive.FBusyUntil := NO_TIME;
      if Drive.FTransferring then
      begin
        if Drive.FFunction = FN_WRITE_HEADER then
          EndTransfer
        else
          LoadSector(Drive);
        continue;
      end;
      case Drive.FFunction of
        FN_OFFSET: Drive.FOffsetMode := true;
        FN_RETURN: Drive.FOffsetMode := false;
        FN_UNLOAD: Drive.FVolumeValid := false;
      end;
      Drive.FAttention := true;
    end;
end;

{ Move the words of one sector. A partly written one ends in zeros. }
procedure TRh70.LoadSector(Drive: TRpDrive);
var
  Blank: TBytes;
begin
  if Drive.FFunction = FN_WRITE then
  begin
    Blank := nil;
    SetLength(Blank, RP_SECTOR);
    Move(Blank, dirFromMemory);
    exit;
  end;
  inc(Drive.SectorsRead);
  if Drive.FFunction = FN_WRITE_CHECK then
    Move(Drive.Image.ReadSector(Drive.DiskAddress), dirCompare)
  else
    Move(Drive.Image.ReadSector(Drive.DiskAddress), dirToMemory);
end;

procedure TRh70.BufferDone(Stop: boolean);
var
  Drive: TRpDrive;
begin
  Drive := FDrives[FUnit];
  if Drive.FFunction = FN_WRITE then
  begin
    inc(Drive.SectorsWritten);
    Drive.Image.WriteSector(Drive.DiskAddress, FBuffer);
  end;
  Drive.NextSector;
  if Stop then
    EndTransfer
  else if Drive.FLastSector then
  begin
    Drive.SetError(ER_OVERRUN);
    EndTransfer;
  end
  else
    LoadSector(Drive);
end;

procedure TRh70.EndTransfer;
begin
  Finish(FDrives[FUnit].FEr1 <> 0);
end;

procedure TRh70.Finish(DriveError: boolean);
begin
  FDrives[FUnit].FTransferring := false;
  inherited Finish(DriveError);
end;

procedure TRh70.State(Archive: TStateArchive);
var
  Item: TStateArchive;
  i: integer;
begin
  inherited State(Archive);
  Archive.Int('unit', FUnit);
  for i := 0 to high(FDrives) do
  begin
    Item := Archive.BeginItem('drives', i);
    FDrives[i].State(Item);
    Archive.EndItem('drives', Item);
  end;
end;

function TRh70.BootImage: TDiskImage;
begin
  Result := FDrives[0].Image;
  FDrives[0].FVolumeValid := true;
end;

end.
