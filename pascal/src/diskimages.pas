{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ The files that hold disks, magnetic tapes and paper tapes.

  Disk images are raw sectors without a header, as SIMH uses them. Sectors are
  read from the file and written to it one at a time. A file that is shorter
  than the disk reads as zeros past its end.

  Magnetic tapes are SIMH .tap files, or .tpc files, which cannot be written.

  Counterpart of pdp11/disk_images/container.py. }
unit DiskImages;

{$mode objfpc}{$H+}

interface

uses SysUtils;

const
  RK05_SECTOR            = 512;
  RK05_CYLINDERS         = 203;
  RK05_SURFACES          = 2;
  RK05_SECTORS_PER_TRACK = 12;
  RK05_SECTORS           = RK05_CYLINDERS * RK05_SURFACES * RK05_SECTORS_PER_TRACK;
  RK05_SECTORS_OLD       = 4879;      { written by early versions of eleven13 }

  RX01_SECTOR            = 128;
  RX01_TRACKS            = 77;
  RX01_SECTORS_PER_TRACK = 26;
  RX01_SECTORS           = RX01_TRACKS * RX01_SECTORS_PER_TRACK;

  RL_SECTOR              = 256;
  RL_SECTORS_PER_TRACK   = 40;
  RL_SURFACES            = 2;
  RL01_SECTORS           = 256 * RL_SURFACES * RL_SECTORS_PER_TRACK;
  RL02_SECTORS           = 512 * RL_SURFACES * RL_SECTORS_PER_TRACK;

  RP_SECTOR              = 512;

type
  TRpGeometry = record
    Name: string;
    Cylinders, Surfaces, Sectors: longint;      { sectors per track }
  end;

const
  RpGeometries: array[0..4] of TRpGeometry = (
    (Name: 'RM03'; Cylinders: 823; Surfaces:  5; Sectors: 32),
    (Name: 'RP04'; Cylinders: 411; Surfaces: 19; Sectors: 22),
    (Name: 'RP06'; Cylinders: 815; Surfaces: 19; Sectors: 22),
    (Name: 'RM05'; Cylinders: 823; Surfaces: 19; Sectors: 32),
    (Name: 'RP07'; Cylinders: 630; Surfaces: 32; Sectors: 50));
  RP06_INDEX = 2;

type
  TDiskImage = class
  private
    FHandle: THandle;
    FReadOnly: boolean;
    { Sectors that differ from the file. With a read-only file, everything that was
      written. Otherwise only a bad sector file that is not on the disk yet. }
    FInMemory: array of TBytes;
    FMemoryUsed: boolean;
    procedure Keep(Sector: longint; const Data: TBytes);
    procedure WriteToFile(Sector: longint; const Data: TBytes);
    procedure WriteKept;
  public
    Path: string;
    SectorSize, SectorCount: longint;
    { Opens the file, or creates a blank disk when there is none. MayBeShort: a file
      that ends early is accepted if it holds whole sectors. }
    constructor Create(const APath: string; ASectorSize, ASectorCount: longint;
      MayBeShort: boolean);
    destructor Destroy; override;
    function ReadSector(Sector: longint): TBytes;
    procedure WriteSector(Sector: longint; const Data: TBytes);
    { "path - n sectors x n bytes", for the debugger }
    function Description: string;
    { RL and RP packs came from the factory with a list of their bad sectors on the
      last track. Operating systems read it when they initialise a pack, and take
      zeros to mean that dozens of sectors are bad. This puts an empty list there
      when the last track is blank. }
    procedure AddBadSectorFile(SectorsPerTrack: longint);
  end;

  TTapeRecord = record
    IsMark: boolean;
    Data: TBytes;
  end;

  TTapeStep = (tsRecord, tsMark, tsEnd);      { tsEnd: no more tape in that direction }

  TTapeImage = class
  private
    FRecords: array of TTapeRecord;
    FOffsets: array of int64;                 { of each record in the file, once rewritten }
    FCount: longint;
    FPosition: longint;
    FRewritten: boolean;                      { the file has the layout in FOffsets }
    procedure Add(IsMark: boolean; const Data: TBytes);
    procedure ParseTap(const Data: TBytes);
    procedure ParseTpc(const Data: TBytes);
    procedure WriteHere(IsMark: boolean; const Data: TBytes);
    procedure SetPosition(Value: longint);
  public
    Path: string;
    Writable: boolean;
    constructor Create(const APath: string);
    { Move over one record. The record's data is in Data. }
    function ReadForward(out Data: TBytes): TTapeStep;
    function SpaceBack(out Data: TBytes): TTapeStep;
    { Writing erases everything that comes after the new record. }
    procedure WriteRecord(const Data: TBytes);
    procedure WriteMark;
    procedure Rewind;
    function AtStart: boolean;
    { Number of records before the head }
    property Position: longint read FPosition write SetPosition;
    property Count: longint read FCount;
  end;

  TPaperTape = class
    Path: string;
    Data: TBytes;
    constructor Create(const APath: string);
  end;

{ --disk: the size of the file tells what kind of disk it is. A missing file becomes
  a blank RK05. }
function OpenDiskImage(const Path: string): TDiskImage;
function OpenRk05(const Path: string): TDiskImage;
function OpenRl(const Path: string): TDiskImage;
function OpenRp(const Path: string): TDiskImage;
{ Index into RpGeometries of a disk with this many sectors, or -1 }
function FindRpGeometry(SectorCount: longint): integer;

function ReadWholeFile(const Path: string): TBytes;

implementation

uses Math, EmuErrors;

const
  TAP_END_OF_MEDIUM = $FFFFFFFF;
  TAP_ERASE_GAP     = $FFFFFFFE;
  TAP_ERROR_FLAG    = $80000000;      { the record was read with an error }

function SizeOfFile(const Path: string): int64;
var
  Handle: THandle;
begin
  Handle := FileOpen(Path, fmOpenRead or fmShareDenyNone);
  if Handle = THandle(-1) then
    raise EUserError.CreateFmt('cannot open %s: %s', [Path, SysErrorMessage(GetLastOSError)]);
  Result := FileSeek(Handle, int64(0), fsFromEnd);
  FileClose(Handle);
end;

{ 0 for a file that does not exist }
function ExistingSize(const Path: string): int64;
begin
  Result := 0;
  if FileExists(Path) then
    Result := SizeOfFile(Path);
end;

function ReadWholeFile(const Path: string): TBytes;
var
  Handle: THandle;
  Done, Count: longint;
begin
  Result := nil;
  Handle := FileOpen(Path, fmOpenRead or fmShareDenyNone);
  if Handle = THandle(-1) then
    raise EUserError.CreateFmt('cannot open %s: %s', [Path, SysErrorMessage(GetLastOSError)]);
  try
    SetLength(Result, FileSeek(Handle, int64(0), fsFromEnd));
    FileSeek(Handle, int64(0), fsFromBeginning);
    Done := 0;
    while Done < length(Result) do
    begin
      Count := FileRead(Handle, Result[Done], length(Result) - Done);
      if Count <= 0 then
        raise EUserError.CreateFmt('cannot read %s', [Path]);
      inc(Done, Count);
    end;
  finally
    FileClose(Handle);
  end;
end;

{ -- disks -------------------------------------------------------------------------- }

constructor TDiskImage.Create(const APath: string; ASectorSize, ASectorCount: longint;
  MayBeShort: boolean);
var
  Size, FullSize: int64;
begin
  Path := APath;
  SectorSize := ASectorSize;
  SectorCount := ASectorCount;
  FullSize := int64(SectorSize) * SectorCount;
  FHandle := THandle(-1);
  if not FileExists(Path) then
  begin
    FHandle := FileCreate(Path);
    if (FHandle = THandle(-1)) or not FileTruncate(FHandle, FullSize) then
      raise EUserError.CreateFmt('cannot create %s: %s', [Path, SysErrorMessage(GetLastOSError)]);
    FileClose(FHandle);
    Note(Format('%s is a new, blank disk of %d bytes', [Path, FullSize]));
  end;
  FHandle := FileOpen(Path, fmOpenReadWrite or fmShareDenyNone);
  if FHandle = THandle(-1) then
  begin
    FHandle := FileOpen(Path, fmOpenRead or fmShareDenyNone);
    FReadOnly := true;
  end;
  if FHandle = THandle(-1) then
    raise EUserError.CreateFmt('cannot open %s: %s', [Path, SysErrorMessage(GetLastOSError)]);
  if FReadOnly then
    Note(Format('%s is read-only: whatever is written to this disk is lost at the end', [Path]));
  Size := FileSeek(FHandle, int64(0), fsFromEnd);
  if (Size <> FullSize)
    and not (MayBeShort and (Size < FullSize) and (Size mod SectorSize = 0)) then
    raise EUserError.CreateFmt('%s: expected %d bytes (%d x %d), got %d. Is it another kind of disk?',
      [Path, FullSize, SectorCount, SectorSize, Size]);
end;

destructor TDiskImage.Destroy;
begin
  if FHandle <> THandle(-1) then
    FileClose(FHandle);
  inherited;
end;

procedure TDiskImage.Keep(Sector: longint; const Data: TBytes);
begin
  if FInMemory = nil then
    SetLength(FInMemory, SectorCount);
  FInMemory[Sector] := copy(Data);
  FMemoryUsed := true;
end;

function TDiskImage.ReadSector(Sector: longint): TBytes;
begin
  if (Sector < 0) or (Sector >= SectorCount) then
    raise EEmulationError.CreateFmt('%s: there is no sector %d', [Path, Sector]);
  if FMemoryUsed and (FInMemory[Sector] <> nil) then
    exit(copy(FInMemory[Sector]));
  Result := nil;
  SetLength(Result, SectorSize);             { zeros }
  FileSeek(FHandle, int64(Sector) * SectorSize, fsFromBeginning);
  if FileRead(FHandle, Result[0], SectorSize) < 0 then
    raise EUserError.CreateFmt('cannot read %s: %s', [Path, SysErrorMessage(GetLastOSError)]);
end;

procedure TDiskImage.WriteToFile(Sector: longint; const Data: TBytes);
begin
  FileSeek(FHandle, int64(Sector) * SectorSize, fsFromBeginning);
  if FileWrite(FHandle, Data[0], SectorSize) <> SectorSize then
    raise EUserError.CreateFmt('cannot write to %s: %s', [Path, SysErrorMessage(GetLastOSError)]);
end;

procedure TDiskImage.WriteKept;
var
  i: longint;
begin
  FMemoryUsed := false;
  for i := 0 to SectorCount - 1 do
    if FInMemory[i] <> nil then
      WriteToFile(i, FInMemory[i]);
  FInMemory := nil;
end;

procedure TDiskImage.WriteSector(Sector: longint; const Data: TBytes);
begin
  if (Sector < 0) or (Sector >= SectorCount) then
    raise EEmulationError.CreateFmt('%s: there is no sector %d', [Path, Sector]);
  if FReadOnly then
    Keep(Sector, Data)
  else
  begin
    if FMemoryUsed then
      WriteKept;
    WriteToFile(Sector, Data);
  end;
end;

function TDiskImage.Description: string;
begin
  Result := Format('%s - %d sectors x %d bytes', [Path, SectorCount, SectorSize]);
end;

procedure TDiskImage.AddBadSectorFile(SectorsPerTrack: longint);
var
  First, i, j: longint;
  Data: TBytes;
begin
  First := SectorCount - SectorsPerTrack;
  for i := First to SectorCount - 1 do
  begin
    Data := ReadSector(i);
    for j := 0 to high(Data) do
      if Data[j] <> 0 then
        exit;
  end;
  { The pack's serial number, two words of zero, and all ones for "no more" }
  FillChar(Data[0], length(Data), $FF);
  PWord(Data)[0] := &12345;
  PWord(Data)[1] := &12345;
  PWord(Data)[2] := 0;
  PWord(Data)[3] := 0;
  for i := First to First + 9 do
    Keep(i, Data);
end;

function OpenRk05(const Path: string): TDiskImage;
begin
  if ExistingSize(Path) = RK05_SECTOR * RK05_SECTORS_OLD then
    Result := TDiskImage.Create(Path, RK05_SECTOR, RK05_SECTORS_OLD, false)
  else
    Result := TDiskImage.Create(Path, RK05_SECTOR, RK05_SECTORS, true);
end;

function FindRpGeometry(SectorCount: longint): integer;
begin
  for Result := 0 to high(RpGeometries) do
    with RpGeometries[Result] do
      if Cylinders * Surfaces * Sectors = SectorCount then
        exit;
  Result := -1;
end;

{ An exact size gives the drive type. Any other size, up to that of an RP06, is taken
  for an RP06: SIMH writes an image only up to the last sector that was used. }
function OpenRp(const Path: string): TDiskImage;
var
  Size: int64;
  Index: integer;
begin
  Size := ExistingSize(Path);
  if Size mod RP_SECTOR <> 0 then
    raise EUserError.CreateFmt('%s: %d bytes is not a whole number of 512-byte sectors',
      [Path, Size]);
  Index := FindRpGeometry(Size div RP_SECTOR);
  if Index < 0 then
    Index := RP06_INDEX;
  with RpGeometries[Index] do
  begin
    Result := TDiskImage.Create(Path, RP_SECTOR, Cylinders * Surfaces * Sectors, true);
    Result.AddBadSectorFile(Sectors);
  end;
end;

function OpenRl(const Path: string): TDiskImage;
var
  Size: int64;
  Sectors: longint;
begin
  Size := ExistingSize(Path);
  if (Size mod RL_SECTOR <> 0) or (Size > RL_SECTOR * RL02_SECTORS) then
    raise EUserError.CreateFmt('%s: %d bytes is not an RL01 or RL02 disk (an RL01 has %d, an '
      + 'RL02 up to %d, in sectors of 256)', [Path, Size, RL_SECTOR * RL01_SECTORS,
      RL_SECTOR * RL02_SECTORS]);
  Sectors := RL02_SECTORS;
  if Size = RL_SECTOR * RL01_SECTORS then
    Sectors := RL01_SECTORS;
  Result := TDiskImage.Create(Path, RL_SECTOR, Sectors, true);
  Result.AddBadSectorFile(RL_SECTORS_PER_TRACK);
end;

function OpenDiskImage(const Path: string): TDiskImage;
var
  Size: int64;
begin
  if not FileExists(Path) then
    exit(OpenRk05(Path));
  Size := SizeOfFile(Path);
  if (Size = RK05_SECTOR * RK05_SECTORS) or (Size = RK05_SECTOR * RK05_SECTORS_OLD) then
    Result := OpenRk05(Path)
  else if Size = RX01_SECTOR * RX01_SECTORS then
    Result := TDiskImage.Create(Path, RX01_SECTOR, RX01_SECTORS, false)
  else if (Size mod RP_SECTOR = 0) and (FindRpGeometry(Size div RP_SECTOR) >= 0) then
    Result := OpenRp(Path)
  else
    raise EUserError.CreateFmt('%s: %d bytes is not the size of a known disk (RK05 %d, RX01 %d, '
      + 'RP06 %d). Use --rl for RL01 and RL02 images, --rk for short RK05 images, and --rp for '
      + 'other RP and RM images', [Path, Size, RK05_SECTOR * RK05_SECTORS,
      RX01_SECTOR * RX01_SECTORS, RP_SECTOR * 815 * 19 * 22]);
end;

{ -- magnetic tapes: each record is its length (32 bits), its data padded to an even
  number of bytes, and the length again. Length 0 alone is a tape mark. ------------- }

constructor TTapeImage.Create(const APath: string);
var
  Handle: THandle;
begin
  Path := APath;
  Writable := LowerCase(ExtractFileExt(Path)) <> '.tpc';
  if not FileExists(Path) then
  begin
    Handle := FileCreate(Path);
    if Handle = THandle(-1) then
      raise EUserError.CreateFmt('cannot create %s: %s', [Path, SysErrorMessage(GetLastOSError)]);
    FileClose(Handle);
    Note(Format('%s is a new, blank tape', [Path]));
  end
  else if Writable then
  begin
    ParseTap(ReadWholeFile(Path));
    Handle := FileOpen(Path, fmOpenReadWrite or fmShareDenyNone);
    Writable := Handle <> THandle(-1);
    if Writable then
      FileClose(Handle);
  end
  else
    ParseTpc(ReadWholeFile(Path));
end;

procedure TTapeImage.Add(IsMark: boolean; const Data: TBytes);
begin
  if FCount = length(FRecords) then
    SetLength(FRecords, 2 * FCount + 64);
  FRecords[FCount].IsMark := IsMark;
  FRecords[FCount].Data := Data;
  inc(FCount);
end;

{ Programs disagree on whether an odd record is padded: accept both. }
procedure TTapeImage.ParseTap(const Data: TBytes);
var
  At, Next: int64;
  Len: longword;

  function LengthAt(Offset: int64): longword;
  begin
    Move(Data[Offset], Result, 4);
  end;

begin
  At := 0;
  while At + 4 <= length(Data) do
  begin
    Len := LengthAt(At);
    inc(At, 4);
    if Len = TAP_END_OF_MEDIUM then
      exit;
    if Len = TAP_ERASE_GAP then
      continue;
    if Len = 0 then
    begin
      Add(true, nil);
      continue;
    end;
    Next := At + int64(Len and not TAP_ERROR_FLAG);
    if Next + 4 > length(Data) then
      raise EUserError.CreateFmt('%s: the tape ends in the middle of a record', [Path]);
    Add(false, copy(Data, At, Next - At));
    if odd(Next - At) and (Next + 5 <= length(Data)) and (LengthAt(Next + 1) = Len) then
      inc(Next);
    if LengthAt(Next) <> Len then
      raise EUserError.CreateFmt('%s: damaged record at byte %d (its two lengths differ)',
        [Path, At - 4]);
    At := Next + 4;
  end;
  if At <> length(Data) then
    raise EUserError.CreateFmt('%s: there is something after the last record', [Path]);
end;

{ TPC: a 16-bit length before each record, and padding }
procedure TTapeImage.ParseTpc(const Data: TBytes);
var
  At: int64;
  Len: longint;
begin
  At := 0;
  while At + 2 <= length(Data) do
  begin
    Len := Data[At] or Data[At + 1] shl 8;
    inc(At, 2);
    if Len = 0 then
    begin
      Add(true, nil);
      continue;
    end;
    if At + Len > length(Data) then
      raise EUserError.CreateFmt('%s: the tape ends in the middle of a record', [Path]);
    Add(false, copy(Data, At, Len));
    inc(At, Len + Len and 1);
  end;
end;

function TTapeImage.ReadForward(out Data: TBytes): TTapeStep;
begin
  Data := nil;
  if FPosition >= FCount then
    exit(tsEnd);
  Data := FRecords[FPosition].Data;
  Result := tsRecord;
  if FRecords[FPosition].IsMark then
    Result := tsMark;
  inc(FPosition);
end;

function TTapeImage.SpaceBack(out Data: TBytes): TTapeStep;
begin
  Data := nil;
  if FPosition = 0 then
    exit(tsEnd);
  dec(FPosition);
  Data := FRecords[FPosition].Data;
  Result := tsRecord;
  if FRecords[FPosition].IsMark then
    Result := tsMark;
end;

{ The bytes of one record in a .tap file }
function Frame(const Item: TTapeRecord): TBytes;
var
  Len: longword;
begin
  Result := nil;
  Len := length(Item.Data);
  if Item.IsMark then
  begin
    SetLength(Result, 4);
    exit;
  end;
  SetLength(Result, 8 + Len + Len and 1);
  Move(Len, Result[0], 4);
  if Len > 0 then
    Move(Item.Data[0], Result[4], Len);
  Move(Len, Result[length(Result) - 4], 4);
end;

procedure TTapeImage.WriteHere(IsMark: boolean; const Data: TBytes);
var
  Handle: THandle;
  First, i: longint;
  At: int64;
  Bytes: TBytes;
  Failed: boolean;
begin
  FCount := FPosition;
  Add(IsMark, copy(Data));
  inc(FPosition);
  { The first time, write the whole file, because it may have gaps in it. }
  First := 0;
  if FRewritten then
    First := FCount - 1;
  if length(FOffsets) < FCount + 1 then
    SetLength(FOffsets, 2 * FCount + 64);
  Handle := FileOpen(Path, fmOpenReadWrite or fmShareDenyNone);
  if Handle = THandle(-1) then
    raise EUserError.CreateFmt('cannot write to %s: %s', [Path, SysErrorMessage(GetLastOSError)]);
  At := FOffsets[First];
  FileSeek(Handle, At, fsFromBeginning);
  Failed := false;
  for i := First to FCount - 1 do
  begin
    Bytes := Frame(FRecords[i]);
    Failed := Failed or (FileWrite(Handle, Bytes[0], length(Bytes)) <> length(Bytes));
    inc(At, length(Bytes));
    FOffsets[i + 1] := At;
  end;
  Failed := not FileTruncate(Handle, At) or Failed;
  FileClose(Handle);
  if Failed then
    raise EUserError.CreateFmt('cannot write to %s', [Path]);
  FRewritten := true;
end;

procedure TTapeImage.WriteRecord(const Data: TBytes);
begin
  WriteHere(false, Data);
end;

procedure TTapeImage.WriteMark;
begin
  WriteHere(true, nil);
end;

procedure TTapeImage.Rewind;
begin
  FPosition := 0;
end;

function TTapeImage.AtStart: boolean;
begin
  Result := FPosition = 0;
end;

procedure TTapeImage.SetPosition(Value: longint);
begin
  FPosition := EnsureRange(Value, 0, FCount);
end;

{ -- paper tape: just the bytes -------------------------------------------------------- }

constructor TPaperTape.Create(const APath: string);
var
  Handle: THandle;
begin
  Path := APath;
  if FileExists(Path) then
    Data := ReadWholeFile(Path)
  else
  begin
    Handle := FileCreate(Path);
    if Handle = THandle(-1) then
      raise EUserError.CreateFmt('cannot create %s: %s', [Path, SysErrorMessage(GetLastOSError)]);
    FileClose(Handle);
  end;
end;

end.
