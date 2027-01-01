{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ Snapshots: the whole state of the machine in a file, to go on from later.

  The file is JSON: a header, and in "core" the state itself, which is JSON too, packed
  with zlib and written in base64. The Python version reads and writes the same files.
  Disks and tapes are not in it, only their names: attach the same ones again.

  Counterpart of pdp11/control/snapshot.py. }
unit Snapshot;

{$mode objfpc}{$H+}

interface

uses fpjson, Machine;

procedure SaveSnapshot(Machine: TMachine; const Path: string);
procedure RestoreSnapshot(Machine: TMachine; const Path: string);

{ The state as JSON text, with the keys in alphabetical order }
function StateText(Machine: TMachine): string;
procedure RestoreState(Machine: TMachine; State: TJSONObject);

implementation

uses SysUtils, Classes, DateUtils, jsonparser, base64, zstream, SystemClock, Bus, Board, StateIO,
  DiskImages, EmuErrors;

const
  FILE_FORMAT  = 'eleven13-snapshot';
  FILE_VERSION = 2;

type
  TStateMethod = procedure(Archive: TStateArchive) of object;

function Pack(const Data; Size: longint): string;
var
  Target: TStringStream;
  Packer: TCompressionStream;
begin
  Target := TStringStream.Create('');
  try
    Packer := TCompressionStream.Create(clmax, Target);
    try
      Packer.WriteBuffer(Data, Size);
    finally
      Packer.Free;
    end;
    Result := EncodeStringBase64(Target.DataString);
  finally
    Target.Free;
  end;
end;

function Unpack(const Text: string): string;
var
  Source, Target: TStringStream;
  Unpacker: TDecompressionStream;
  Buffer: array[0..65535] of byte;
  Count: longint;
begin
  Source := TStringStream.Create(DecodeStringBase64(Text));
  Target := TStringStream.Create('');
  Unpacker := TDecompressionStream.Create(Source);
  try
    repeat
      Count := Unpacker.Read(Buffer, sizeof(Buffer));
      Target.WriteBuffer(Buffer, Count);
    until Count = 0;
    Result := Target.DataString;
  finally
    Unpacker.Free;
    Target.Free;
    Source.Free;
  end;
end;

{ -- saving ------------------------------------------------------------------------------ }

function PackWords(const Words: TWordArray): TJSONObject;
begin
  Result := TJSONObject.Create;
  Result.Add('words', length(Words));
  Result.Add('data', Pack(Words[0], 2 * length(Words)));
end;

function EventState(Machine: TMachine; const Event: TClockEvent): TJSONObject;
var
  Ref: TJSONObject;
begin
  if EventNames[Event.Kind] = '' then
    raise EUserError.Create('no snapshot is possible while the TQK11 tape is moving');
  Ref := TJSONObject.Create;
  if Event.Target = Machine.Cpu then
    Ref.Add('obj', 'cpu')
  else
  begin
    Ref.Add('obj', TBusDevice(Event.Target).Base);
    Ref.Add('dev_name', TBusDevice(Event.Target).Name);
  end;
  Ref.Add('name', EventNames[Event.Kind]);
  Result := TJSONObject.Create;
  Result.Add('due', Event.Due);
  Result.Add('seq', Event.Seq);
  Result.Add('ref', Ref);
end;

procedure SavePart(Archive: TStateArchive; const Name: string; Save: TStateMethod);
var
  Part: TStateArchive;
begin
  Part := Archive.BeginPart(Name);
  Save(Part);
  Archive.EndPart(Name, Part);
end;

function MachineState(Machine: TMachine): TJSONObject;
var
  Board: TSystemBoard;
  Archive, Item: TStateArchive;
  Events: TJSONArray;
  Rom, ClockState: TJSONObject;
  i: integer;
begin
  Board := Machine.Board;
  Archive := TStateArchive.CreateSave;
  try
    Archive.Remark('profile', Board.Profile.Key);
    SavePart(Archive, 'cpu', @Board.State.State);
    if Board.Mmu = nil then
    begin
      Archive.Remark('mmu', '');
      Archive.Remark('map', '');
    end
    else
    begin
      SavePart(Archive, 'mmu', @Board.Mmu.State);
      SavePart(Archive, 'map', @Board.BusMap.State);
    end;
    Archive.Data.Add('ram', PackWords(Board.Ram));
    if Board.Rom = nil then
      Archive.Remark('rom', '')
    else
    begin
      Rom := PackWords(Board.Rom);
      Rom.Add('base', Board.RomBase);
      Archive.Data.Add('rom', Rom);
    end;
    for i := 0 to Board.WindowCount - 1 do
    begin
      Item := Archive.BeginItem('devices', i);
      Item.RemarkInt('address', Board.Windows[i].Base);
      Item.Remark('name', Board.Windows[i].Name);
      Board.Windows[i].AckState(Item);
      SavePart(Item, 'state', @Board.Windows[i].State);
      Archive.EndItem('devices', Item);
    end;
    ClockState := TJSONObject.Create;
    Archive.Data.Add('clock', ClockState);
    ClockState.Add('cycle', Machine.Clock.Cycle);
    ClockState.Add('seq', Machine.Clock.Seq);
    Events := TJSONArray.Create;
    ClockState.Add('events', Events);
    for i := 0 to Machine.Clock.Count - 1 do
      Events.Add(EventState(Machine, Machine.Clock.Pending(i)));
    Archive.Int('cycles_used', Board.CyclesUsed);
    Result := Archive.Release;
  finally
    Archive.Free;
  end;
end;

{ JSON without spaces, with the keys in alphabetical order }
procedure WriteCanonical(Data: TJSONData; Target: TStream);

  procedure Put(const Text: string);
  begin
    Target.WriteBuffer(Text[1], length(Text));
  end;

var
  Keys: Classes.TStringList;
  i: integer;
begin
  if Data is TJSONObject then
  begin
    Keys := Classes.TStringList.Create;
    try
      Keys.UseLocale := false;
      Keys.CaseSensitive := true;
      for i := 0 to Data.Count - 1 do
        Keys.Add(TJSONObject(Data).Names[i]);
      Keys.Sort;
      Put('{');
      for i := 0 to Keys.Count - 1 do
      begin
        if i > 0 then
          Put(',');
        Put('"' + Keys[i] + '":');
        WriteCanonical(TJSONObject(Data).Find(Keys[i]), Target);
      end;
      Put('}');
    finally
      Keys.Free;
    end;
  end
  else if Data is TJSONArray then
  begin
    Put('[');
    for i := 0 to Data.Count - 1 do
    begin
      if i > 0 then
        Put(',');
      WriteCanonical(Data.Items[i], Target);
    end;
    Put(']');
  end
  else
    Put(Data.AsJSON);
end;

function StateText(Machine: TMachine): string;
var
  State: TJSONObject;
  Target: TStringStream;
begin
  State := MachineState(Machine);
  Target := TStringStream.Create('');
  try
    WriteCanonical(State, Target);
    Result := Target.DataString;
  finally
    Target.Free;
    State.Free;
  end;
end;

procedure SaveSnapshot(Machine: TMachine; const Path: string);
var
  Core, Text: string;
  Target: TFileStream;
begin
  Core := StateText(Machine);
  Text := Format('{'#10'  "format": "%s",'#10'  "version": %d,'#10'  "profile": "%s",'#10
    + '  "created": "%s",'#10'  "core": "', [FILE_FORMAT, FILE_VERSION, Machine.Board.Profile.Key,
      FormatDateTime('yyyy"-"mm"-"dd"T"hh":"nn":"ss"Z"', LocalTimeToUniversal(Now))])
    + Pack(Core[1], length(Core)) + '"'#10'}'#10;
  try
    Target := TFileStream.Create(Path, fmCreate);
    try
      Target.WriteBuffer(Text[1], length(Text));
    finally
      Target.Free;
    end;
  except
    on E: EStreamError do
      raise EUserError.CreateFmt('cannot write the snapshot: %s', [E.Message]);
  end;
end;

{ -- restoring --------------------------------------------------------------------------------- }

procedure Bad(const Reason: string);
begin
  raise EUserError.Create('snapshot: ' + Reason);
end;

procedure UnpackWords(State: TJSONObject; const What: string; var Words: TWordArray);
var
  Raw: string;
begin
  if State.Integers['words'] <> length(Words) then
    Bad(Format('it has %d words of %s, this machine %d',
      [State.Integers['words'], What, length(Words)]));
  Raw := Unpack(State.Strings['data']);
  if length(Raw) <> 2 * length(Words) then
    Bad(What + ' is damaged');
  Move(Raw[1], Words[0], length(Raw));
end;

function FindWindow(Machine: TMachine; Address: longint; const Name: string): TBusDevice;
var
  i: integer;
begin
  for i := 0 to Machine.Board.WindowCount - 1 do
  begin
    Result := Machine.Board.Windows[i];
    if (Result.Base = Address) and (Result.Name = Name) then
      exit;
  end;
  Bad(Format('it has a %s at %s, this machine does not', [Name, OctStr(Address, 6)]));
end;

procedure RestoreEvents(Machine: TMachine; List: TJSONArray);
var
  Event: TClockEvent;
  Ref: TJSONObject;
  Name: string;
  i: integer;
  Found: boolean;
begin
  for i := 0 to List.Count - 1 do
  begin
    Event.Due := List.Objects[i].Int64s['due'];
    Event.Seq := List.Objects[i].Int64s['seq'];
    Ref := List.Objects[i].Objects['ref'];
    if Ref.Find('obj').JSONType = jtString then
      Event.Target := Machine.Cpu
    else
      Event.Target := FindWindow(Machine, Ref.Integers['obj'], Ref.Strings['dev_name']);
    Name := Ref.Strings['name'];
    Found := false;
    for Event.Kind in TEventKind do
      if EventNames[Event.Kind] = Name then
      begin
        Found := true;
        break;
      end;
    if not Found then
      Bad('unknown event ' + Name);
    Machine.Clock.Restore(Event);
  end;
end;

procedure RestorePart(State: TJSONObject; const Name: string; Load: TStateMethod);
var
  Part: TStateArchive;
begin
  Part := TStateArchive.CreateLoad(State.Objects[Name]);
  try
    Load(Part);
  finally
    Part.Free;
  end;
end;

procedure RestoreState(Machine: TMachine; State: TJSONObject);
var
  Board: TSystemBoard;
  Archive: TStateArchive;
  List: TJSONArray;
  Entry, ClockState: TJSONObject;
  Window: TBusDevice;
  i: integer;
begin
  Board := Machine.Board;
  if State.Strings['profile'] <> Board.Profile.Key then
    Bad(Format('it is of an %s, this machine is an %s',
      [State.Strings['profile'], Board.Profile.Key]));
  UnpackWords(State.Objects['ram'], 'memory', Board.Ram);
  if not State.Nulls['rom'] then
  begin
    UnpackWords(State.Objects['rom'], 'boot PROM', Board.Rom);
    Board.RomBase := State.Objects['rom'].Integers['base'];
  end;
  if Board.Mmu <> nil then
  begin
    if State.Nulls['mmu'] or State.Nulls['map'] then
      Bad('it has no memory management state');
    RestorePart(State, 'mmu', @Board.Mmu.State);
    RestorePart(State, 'map', @Board.BusMap.State);
  end;
  List := State.Arrays['devices'];
  for i := 0 to List.Count - 1 do
  begin
    Entry := List.Objects[i];
    Window := FindWindow(Machine, Entry.Integers['address'], Entry.Strings['name']);
    RestorePart(Entry, 'state', @Window.State);
    Archive := TStateArchive.CreateLoad(Entry);
    try
      Window.AckState(Archive);
    finally
      Archive.Free;
    end;
  end;
  RestorePart(State, 'cpu', @Board.State.State);
  Board.CyclesUsed := State.Get('cycles_used', 0);
  ClockState := State.Objects['clock'];
  Machine.Clock.Clear;
  Machine.Clock.Cycle := ClockState.Int64s['cycle'];
  Machine.Clock.Seq := ClockState.Int64s['seq'];
  RestoreEvents(Machine, ClockState.Arrays['events']);
  Board.Backplane.Changed := true;
end;

procedure RestoreSnapshot(Machine: TMachine; const Path: string);
var
  Bytes: TBytes;
  Text: string;
  Wrapper, State: TJSONData;
begin
  Bytes := ReadWholeFile(Path);
  SetString(Text, PChar(Bytes), length(Bytes));
  Wrapper := nil;
  State := nil;
  try
    try
      Wrapper := GetJSON(Text);
      if not (Wrapper is TJSONObject)
        or (TJSONObject(Wrapper).Get('format', '') <> FILE_FORMAT) then
        Bad(Path + ' is not a snapshot of eleven13');
      if TJSONObject(Wrapper).Get('version', 0) <> FILE_VERSION then
        Bad(Format('%s has version %d, not %d',
          [Path, TJSONObject(Wrapper).Get('version', 0), FILE_VERSION]));
      State := GetJSON(Unpack(TJSONObject(Wrapper).Strings['core']));
      RestoreState(Machine, State as TJSONObject);
    except
      on E: Exception do
      begin
        if E is EUserError then
          raise;
        raise EUserError.CreateFmt('%s: damaged snapshot (%s)', [Path, E.Message]);
      end;
    end;
  finally
    State.Free;
    Wrapper.Free;
  end;
end;

end.
