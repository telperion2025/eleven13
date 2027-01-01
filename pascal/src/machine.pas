{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ Putting a PDP-11 together from the profile, the command line and --config: memory,
  boot PROM, devices in backplane order, and what is in their drives.

  Counterpart of assemble() in pdp11/main.py, and of pdp11/control/rom_loader.py. }
unit Machine;

{$mode objfpc}{$H+}

interface

uses SysUtils, SystemClock, Board, Cpu, Terminals, Options;

type
  TMachine = class
    Clock: TSystemClock;
    Board: TSystemBoard;
    Cpu: TCpu;
    constructor Create(const Options: TOptions; Terminal: TTerminal);
  end;

implementation

uses fpjson, jsonparser, Profiles, Bus, DiskImages, InstructionSet, EmuErrors,
  Dl11, Kw11, Dz11, Pc11, Rx11, Rk11, Rl11, Rh70Disk, Rh70Tape, Tm11, Tqk11, Vt11;

const
  ROM_BASE  = &173000;
  ROM_WORDS = 512;

type
  TDiskList = array of TDiskImage;
  TTapeList = array of TTapeImage;

{ -- boot PROM ------------------------------------------------------------------------- }

{ What a machine has without --bootrom: a program that prints a line and halts. }
function BuiltInRom: TWordArray;
const
  Greeting = 'eleven13 (non-authentic)'#13#10;
var
  Count: integer;
  c: char;

  procedure Put(const Words: array of word);
  var
    Value: word;
  begin
    for Value in Words do
    begin
      Result[Count] := Value;
      inc(Count);
    end;
  end;

begin
  Result := nil;
  SetLength(Result, ROM_WORDS);
  Count := 0;
  for c in Greeting do
    Put([&012700, ord(c),                      { MOV #c,R0 }
      &010037, &177566,                        { MOV R0,@#XBUF }
      &013701, &177564,                        { wait: MOV @#XCSR,R1 }
      &032701, &200,                           { BIT #200,R1 }
      &001773]);                               { BEQ wait }
end;                                           { HALT: the rest is zero }

function LoadRom(const Path: string): TWordArray;
var
  Data: TBytes;
  i: integer;
begin
  Data := ReadWholeFile(Path);
  if length(Data) <> 2 * ROM_WORDS then
    raise EUserError.CreateFmt('%s: a boot PROM has %d words (%d bytes), not %d bytes',
      [Path, ROM_WORDS, 2 * ROM_WORDS, length(Data)]);
  Result := nil;
  SetLength(Result, ROM_WORDS);
  for i := 0 to ROM_WORDS - 1 do
    Result[i] := Data[2 * i] or Data[2 * i + 1] shl 8;
end;

{ -- --config --------------------------------------------------------------------------- }

procedure ReadConfig(const Path: string; var Memory: longint; var Devices: string);
var
  Data: TJSONData;
  Item: TJSONData;
  Words: int64;
  Bytes: TBytes;
  Text: string;
  i: integer;
begin
  Bytes := ReadWholeFile(Path);
  SetString(Text, PChar(Bytes), length(Bytes));
  Data := nil;
  try
    try
      Data := GetJSON(Text);
      if not (Data is TJSONObject) then
        raise EUserError.CreateFmt('%s: must be a JSON object', [Path]);
      Item := TJSONObject(Data).Find('memory_words');
      if (Item <> nil) and (Memory = 0) then
      begin
        if not TryOctal(Item.AsString, Words) or (Words <= 0) or (Words > &10000000) then
          raise EUserError.CreateFmt('%s: memory_words must be an octal number up to 10000000',
            [Path]);
        Memory := Words;
      end;
      Item := TJSONObject(Data).Find('devices');
      if Item <> nil then
      begin
        Devices := '';
        for i := 0 to Item.Count - 1 do
          Devices := Devices + Item.Items[i].AsString + ' ';
      end;
    except
      on E: Exception do
      begin
        if E is EUserError then
          raise;
        raise EUserError.CreateFmt('%s: %s', [Path, E.Message]);
      end;
    end;
  finally
    Data.Free;
  end;
end;

{ -- devices --------------------------------------------------------------------------------- }

constructor TMachine.Create(const Options: TOptions; Terminal: TTerminal);
var
  Memory: longint;
  Names: TStringArray;
  DeviceNames, Path, Name: string;
  RkImages, RxImages, RpImages, RlImages: TDiskList;
  Tapes, TuTapes: TTapeList;
  PaperTapes: array of TPaperTape;
  Image: TDiskImage;
  IsUnibus: boolean;
  Dz11Vector: longint;

  function Listed(const Wanted: string): boolean;
  var
    Item: string;
  begin
    for Item in Names do
      if Item = Wanted then
        exit(true);
    Result := false;
  end;

  { A device with something to go into its drives is on the machine, listed or not. }
  procedure Need(const Wanted: string; ImageCount: integer);
  begin
    if (ImageCount > 0) and not Listed(Wanted) then
      Insert(Wanted, Names, length(Names));
  end;

  procedure Remove(const Unwanted: string);
  var
    i: integer;
  begin
    for i := high(Names) downto 0 do
      if Names[i] = Unwanted then
        Delete(Names, i, 1);
  end;

  function OptionalDisk(const List: TDiskList; Index: integer): TDiskImage;
  begin
    Result := nil;
    if Index <= high(List) then
      Result := List[Index];
  end;

  procedure Build(const DeviceName: string);
  var
    Tape: TTapeImage;
    PaperTape: TPaperTape;
    Device: TBusDevice;
  begin
    Tape := nil;
    if Tapes <> nil then
      Tape := Tapes[0];
    PaperTape := nil;
    if PaperTapes <> nil then
      PaperTape := PaperTapes[0];
    case DeviceName of
      'dl11_console': Device := TDl11.Create(Clock, Terminal);
      'kw11l': Device := TKw11L.Create(Clock);
      'kw11p': Device := TKw11P.Create(Clock);
      'dz11':
        if IsUnibus then
          Device := TDz11.Create(Clock, 5, Dz11Vector)
        else
          Device := TDz11.Create(Clock, 4, Dz11Vector);
      'rk11_rk05': Device := TRk11.Create(Clock, Board.DmaPort, RkImages);
      'rx11': Device := TRx11.Create(Clock, OptionalDisk(RxImages, 0), OptionalDisk(RxImages, 1));
      'rl11': Device := TRl11.Create(Clock, Board.DmaPort, RlImages);
      'rh70_rp': Device := TRh70.Create(Clock, Board.MassbusPort, RpImages);
      'rh70_tu': Device := TTu45.Create(Clock, Board.MassbusPort, TuTapes);
      'tm11': Device := TTm11.Create(Clock, Board.DmaPort, Tape);
      'tqk11': Device := TTqk11.Create(Clock, Board.DmaPort, Tape);
      'pc11': Device := TPc11.Create(Clock, PaperTape);
    else
      Note(Format('there is no device "%s": ignored', [DeviceName]));
      exit;
    end;
    Board.AttachDevice(Device);
  end;

  procedure IgnoreExtra(const Paths: TStringArray);
  var
    i: integer;
  begin
    for i := 1 to high(Paths) do
      Note(Format('%s ignored: there is only one drive for it', [Paths[i]]));
  end;

begin
  Memory := Options.Memory;
  with MachineProfiles[FindProfile(Options.Machine)] do
  begin
    DeviceNames := DefaultDevices;
    IsUnibus := Bus = busUnibus;
  end;
  if Options.Config <> '' then
    ReadConfig(Options.Config, Memory, DeviceNames);
  Names := TStringArray(DeviceNames.Split([' '], TStringSplitOptions.ExcludeEmpty));
  Clock := TSystemClock.Create;
  Board := TSystemBoard.Create(MachineProfiles[FindProfile(Options.Machine)], Clock, Memory);
  Cpu := TCpu.Create(Board);
  DefineInstructions(Cpu);
  if Options.Switches <> 0 then
  begin
    if Board.SwitchRegister = nil then
      raise EUserError.CreateFmt('--switches: the %s has no console switches', [Options.Machine]);
    Board.SwitchRegister.Switches := Options.Switches;
  end;
  if Board.Profile.PowerOnPc = ROM_BASE then
  begin
    Board.RomBase := ROM_BASE;
    if Options.BootRom <> '' then
      Board.Rom := LoadRom(Options.BootRom)
    else
      Board.Rom := BuiltInRom;
  end
  else if Options.BootRom <> '' then
    Note(Format('--bootrom ignored: the %s has no boot PROM', [Options.Machine]));

  { The first image of a kind goes into drive 0, and so on. }
  RkImages := nil;
  RxImages := nil;
  RpImages := nil;
  RlImages := nil;
  Tapes := nil;
  TuTapes := nil;
  PaperTapes := nil;
  for Path in Options.Disk do
  begin
    Image := OpenDiskImage(Path);
    if Image.SectorSize = RX01_SECTOR then
      Insert(Image, RxImages, length(RxImages))
    else if FindRpGeometry(Image.SectorCount) >= 0 then
      Insert(Image, RpImages, length(RpImages))
    else
      Insert(Image, RkImages, length(RkImages));
  end;
  for Path in Options.Rk do
    Insert(OpenRk05(Path), RkImages, length(RkImages));
  for Path in Options.Rp do
    Insert(OpenRp(Path), RpImages, length(RpImages));
  for Path in Options.Rl do
    Insert(OpenRl(Path), RlImages, length(RlImages));
  for Path in Options.Tape do
    Insert(TTapeImage.Create(Path), Tapes, length(Tapes));
  for Path in Options.Tu do
    Insert(TTapeImage.Create(Path), TuTapes, length(TuTapes));
  if (Tapes <> nil) and (TuTapes <> nil) then
    raise EUserError.Create('--tape and --tu exclude each other: the TM11 and the TU45 have the '
      + 'same interrupt vector');
  for Path in Options.PaperTape do
    Insert(TPaperTape.Create(Path), PaperTapes, length(PaperTapes));
  if length(RxImages) > 2 then
    raise EUserError.CreateFmt('the RX11 has two drives, not %d', [length(RxImages)]);

  Need('rk11_rk05', length(RkImages));
  Need('rx11', length(RxImages));
  Need('rh70_rp', length(RpImages));
  Need('rh70_tu', length(TuTapes));
  Need('rl11', length(RlImages));
  Need('pc11', length(PaperTapes));
  if TuTapes <> nil then
    Remove('tm11');
  if (Tapes <> nil) and not Listed('tm11') and not Listed('tqk11') then
    if IsUnibus then
      Need('tm11', 1)
    else
      Need('tqk11', 1);
  { Vectors from 300 up go to DL11s first, and then to DZ11s. }
  Dz11Vector := DZ11_VECTOR;
  if Options.Line2 <> '' then
    Dz11Vector := LINE2_VECTOR + &10;
  for Name in Names do
    Build(Name);
  IgnoreExtra(Options.Tape);
  IgnoreExtra(Options.PaperTape);
  if Options.Line2 <> '' then
    Board.AttachDevice(TDl11.Create(Clock, TDeviceTerminal.Create(Options.Line2), LINE2_BASE,
      LINE2_VECTOR));
  if Options.Vt11 then
    Board.AttachDevice(TVt11.Create(Clock, Board.DmaPort));
end;

end.
