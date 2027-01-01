{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ Reading and writing the state of the machine's parts as JSON, for snapshots.

  A part has one State(Archive) method that names each of its fields once. The
  same method saves and restores: TStateArchive knows which of the two is going
  on. The names are those that the Python version uses, so that a snapshot
  written by either version can be read by the other. }
unit StateIO;

{$mode objfpc}{$H+}

interface

uses SysUtils, fpjson;

const
  NO_TIME = -1;     { for OptTime: "not scheduled", null in the snapshot }

type
  TStateArchive = class
  private
    FSaving: boolean;
    FObject: TJSONObject;
    FOwnsObject: boolean;
    function Find(const Name: string): TJSONData;
  public
    constructor CreateSave;
    { Reads from an object that the caller keeps }
    constructor CreateLoad(Source: TJSONObject);
    destructor Destroy; override;
    { The JSON object written so far, which then belongs to the caller }
    function Release: TJSONObject;

    procedure Int(const Name: string; var Value: longint);
    procedure Long(const Name: string; var Value: int64);
    procedure Bool(const Name: string; var Value: boolean);
    procedure OptTime(const Name: string; var Value: int64);
    procedure Hex(const Name: string; var Value: TBytes);
    procedure Ints(const Name: string; var Values: array of longint);
    procedure Quads(const Name: string; var Values: array of qword);
    { A list of any length }
    procedure IntList(const Name: string; var Values: specialize TArray<longint>);
    { Text that is only written, such as the path of an image. Reading checks
      that it is there. An empty string is null. }
    procedure Remark(const Name, Value: string);
    procedure RemarkList(const Name: string; const Values: array of string);
    { Reading: was this remark empty? }
    function IsNull(const Name: string): boolean;
    procedure RemarkInt(const Name: string; Value: longint);

    { For lists of parts. Save: add the object of a nested archive. Load: get
      one. The caller frees the archive. }
    function BeginItem(const ListName: string; Index: integer): TStateArchive;
    procedure EndItem(const ListName: string; Item: TStateArchive);
    function BeginPart(const Name: string): TStateArchive;
    procedure EndPart(const Name: string; Part: TStateArchive);
    function ListCount(const Name: string): integer;

    property Saving: boolean read FSaving;
    property Data: TJSONObject read FObject;
  end;

function BytesToHex(const Bytes: TBytes): string;
function HexToBytes(const Text: string): TBytes;

implementation

uses EmuErrors;

const
  HexDigits: array[0..15] of char = '0123456789abcdef';

function BytesToHex(const Bytes: TBytes): string;
var
  i: integer;
begin
  Result := '';
  SetLength(Result, 2 * length(Bytes));
  for i := 0 to high(Bytes) do
  begin
    Result[2 * i + 1] := HexDigits[Bytes[i] shr 4];
    Result[2 * i + 2] := HexDigits[Bytes[i] and 15];
  end;
end;

function HexToBytes(const Text: string): TBytes;
var
  i: integer;
begin
  Result := nil;
  if odd(length(Text)) then
    raise EUserError.Create('snapshot: bad hexadecimal data');
  SetLength(Result, length(Text) div 2);
  for i := 0 to high(Result) do
    try
      Result[i] := StrToInt('$' + copy(Text, 2 * i + 1, 2));
    except
      on EConvertError do
        raise EUserError.Create('snapshot: bad hexadecimal data');
    end;
end;

constructor TStateArchive.CreateSave;
begin
  FSaving := true;
  FObject := TJSONObject.Create;
  FOwnsObject := true;
end;

constructor TStateArchive.CreateLoad(Source: TJSONObject);
begin
  FSaving := false;
  FObject := Source;
end;

destructor TStateArchive.Destroy;
begin
  if FOwnsObject then
    FObject.Free;
  inherited;
end;

function TStateArchive.Release: TJSONObject;
begin
  FOwnsObject := false;
  Result := FObject;
end;

function TStateArchive.Find(const Name: string): TJSONData;
begin
  Result := FObject.Find(Name);
  if Result = nil then
    raise EUserError.CreateFmt('snapshot: ''%s'' is missing', [Name]);
end;

procedure TStateArchive.Int(const Name: string; var Value: longint);
begin
  if FSaving then
    FObject.Add(Name, Value)
  else
    Value := Find(Name).AsInteger;
end;

procedure TStateArchive.Long(const Name: string; var Value: int64);
begin
  if FSaving then
    FObject.Add(Name, Value)
  else
    Value := Find(Name).AsInt64;
end;

procedure TStateArchive.Bool(const Name: string; var Value: boolean);
begin
  if FSaving then
    FObject.Add(Name, Value)
  else
    Value := Find(Name).AsBoolean;
end;

procedure TStateArchive.OptTime(const Name: string; var Value: int64);
var
  Item: TJSONData;
begin
  if FSaving then
  begin
    if Value = NO_TIME then
      FObject.Add(Name, TJSONNull.Create)
    else
      FObject.Add(Name, Value);
    exit;
  end;
  Item := Find(Name);
  if Item.IsNull then
    Value := NO_TIME
  else
    Value := Item.AsInt64;
end;

procedure TStateArchive.Hex(const Name: string; var Value: TBytes);
begin
  if FSaving then
    FObject.Add(Name, BytesToHex(Value))
  else
    Value := HexToBytes(Find(Name).AsString);
end;

procedure TStateArchive.Ints(const Name: string; var Values: array of longint);
var
  List: TJSONArray;
  i: integer;
begin
  if FSaving then
  begin
    List := TJSONArray.Create;
    FObject.Add(Name, List);
    for i := 0 to high(Values) do
      List.Add(Values[i]);
    exit;
  end;
  List := Find(Name) as TJSONArray;
  if List.Count <> length(Values) then
    raise EUserError.CreateFmt('snapshot: ''%s'' has %d values, not %d',
      [Name, List.Count, length(Values)]);
  for i := 0 to high(Values) do
    Values[i] := List.Items[i].AsInteger;
end;

procedure TStateArchive.Quads(const Name: string; var Values: array of qword);
var
  List: TJSONArray;
  i: integer;
begin
  if FSaving then
  begin
    List := TJSONArray.Create;
    FObject.Add(Name, List);
    for i := 0 to high(Values) do
      List.Add(TJSONQWordNumber.Create(Values[i]));
    exit;
  end;
  List := Find(Name) as TJSONArray;
  if List.Count <> length(Values) then
    raise EUserError.CreateFmt('snapshot: ''%s'' has %d values, not %d',
      [Name, List.Count, length(Values)]);
  for i := 0 to high(Values) do
    Values[i] := List.Items[i].AsQWord;
end;

procedure TStateArchive.IntList(const Name: string; var Values: specialize TArray<longint>);
begin
  if not FSaving then
    SetLength(Values, ListCount(Name));
  Ints(Name, Values);
end;

procedure TStateArchive.Remark(const Name, Value: string);
begin
  if not FSaving then
    Find(Name)
  else if Value = '' then
    FObject.Add(Name, TJSONNull.Create)
  else
    FObject.Add(Name, Value);
end;

procedure TStateArchive.RemarkList(const Name: string; const Values: array of string);
var
  List: TJSONArray;
  Value: string;
begin
  if not FSaving then
  begin
    Find(Name);
    exit;
  end;
  List := TJSONArray.Create;
  FObject.Add(Name, List);
  for Value in Values do
    if Value = '' then
      List.Add(TJSONNull.Create)
    else
      List.Add(Value);
end;

function TStateArchive.IsNull(const Name: string): boolean;
begin
  Result := Find(Name).IsNull;
end;

procedure TStateArchive.RemarkInt(const Name: string; Value: longint);
begin
  if FSaving then
    FObject.Add(Name, Value)
  else
    Find(Name);
end;

function TStateArchive.ListCount(const Name: string): integer;
begin
  Result := (Find(Name) as TJSONArray).Count;
end;

function TStateArchive.BeginItem(const ListName: string; Index: integer): TStateArchive;
var
  List: TJSONArray;
begin
  if FSaving then
    exit(TStateArchive.CreateSave);
  List := Find(ListName) as TJSONArray;
  if Index >= List.Count then
    raise EUserError.CreateFmt('snapshot: ''%s'' has only %d entries', [ListName, List.Count]);
  Result := TStateArchive.CreateLoad(List.Objects[Index]);
end;

procedure TStateArchive.EndItem(const ListName: string; Item: TStateArchive);
begin
  if FSaving then
  begin
    if FObject.Find(ListName) = nil then
      FObject.Add(ListName, TJSONArray.Create);
    FObject.Arrays[ListName].Add(Item.Release);
  end;
  Item.Free;
end;

function TStateArchive.BeginPart(const Name: string): TStateArchive;
begin
  if FSaving then
    Result := TStateArchive.CreateSave
  else
    Result := TStateArchive.CreateLoad(Find(Name) as TJSONObject);
end;

procedure TStateArchive.EndPart(const Name: string; Part: TStateArchive);
begin
  if FSaving then
    FObject.Add(Name, Part.Release);
  Part.Free;
end;

end.
