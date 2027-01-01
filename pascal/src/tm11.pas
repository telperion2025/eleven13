{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ TM11 controller with one TU10 magnetic tape drive.

    172520 MTS    status
    172522 MTC    <15> error, <14:13> density, <12> clear, <10:8> drive, <7> ready,
                  <6> interrupt enable, <5:4> address bits 17-16, <3:1> function,
                  <0> go
    172524 MTBRC  byte or record count, two's complement
    172526 MTCMA  memory address
    172530 MTD    data buffer
    172532 MTRD   maintenance

  A transfer takes one bus cycle for each byte.

  Counterpart of pdp11/devices/tm11.py. }
unit Tm11;

{$mode objfpc}{$H+}

interface

uses SysUtils, Math, SystemClock, Bus, StateIO, DiskImages;

const
  TM11_BASE = &172520;

  RECORD_CYCLES = 1024;                { until a record comes up }
  REWIND_CYCLES = &7464100;         { about 2 seconds }

type
  { The order is that of the snapshots. }
  TTm11Stream = (tmNone, tmReading, tmWriting);

  TTm11 = class(TBusDevice)
  private
    FDma: TDmaHost;
    FTape: TTapeImage;                 { nil: no tape }
    FWritable: boolean;
    FMts, FMtc, FMtbrc, FMtcma, FMtd, FMtrd: longint;
    FStream: TTm11Stream;
    FBuffer: TBytes;
    FPosition: longint;                { bytes read out of the buffer }
    FRemaining: longint;               { bytes still to be moved }
    FAddress: longint;                 { 18 bits }
    FSpaceLeft: longint;               { records still to be skipped }
    FSpaceBack: boolean;
    procedure SetStream(Value: TTm11Stream);
    procedure UpdateStatus;
    procedure Go(Func: longint);
    procedure RecordReady;
    procedure SpaceOne;
    procedure StreamDone;
    procedure Finish(StatusBits: longint);
  protected
    procedure HandleEvent(Kind: TEventKind); override;
  public
    constructor Create(AClock: TSystemClock; ADma: TDmaHost; ATape: TTapeImage);
    procedure Reset; override;
    function ReadWord(Offset: longint): longint; override;
    procedure WriteWord(Offset, Value: longint); override;
    function ReadByte(Offset: longint): longint; override;
    procedure WriteByte(Offset, Value: longint); override;
    procedure Tick; override;
    procedure GetRequests(var Requests: TInterruptRequests); override;
    procedure State(Archive: TStateArchive); override;
    property Tape: TTapeImage read FTape;
  end;

implementation

const
  MTS   = &00;
  MTC   = &02;
  MTBRC = &04;
  MTCMA = &06;
  MTD   = &10;

  C_ERROR    = &100000;
  C_CLEAR    = &010000;
  C_DRIVE    = &003400;
  C_READY    = &000200;
  C_IE       = &000100;
  C_ADDRESS  = &000060;
  C_FUNCTION = &000016;
  C_GO       = &000001;
  C_RW       = &067576;

  FN_UNLOAD         = 0;
  FN_READ           = 1;
  FN_WRITE          = 2;
  FN_WRITE_MARK     = 3;
  FN_SPACE_FORWARD  = 4;
  FN_SPACE_BACK     = 5;
  FN_WRITE_EXTENDED = 6;               { with a longer gap before the record }
  FN_REWIND         = 7;

  S_ILLEGAL    = &100000;
  S_MARK       = &040000;
  S_END        = &002000;              { end of tape }
  S_LONG       = &001000;              { the record is longer than the count }
  S_BAD        = &000400;
  S_NO_MEMORY  = &000200;
  S_ONLINE     = &000100;
  S_START      = &000040;              { beginning of tape }
  S_LOCKED     = &000004;
  S_REWINDING  = &000002;
  S_READY      = &000001;
  S_ERRORS     = &177600;

  VECTOR = &224;
  LEVEL  = 5;

constructor TTm11.Create(AClock: TSystemClock; ADma: TDmaHost; ATape: TTapeImage);
begin
  inherited Create(AClock, 'TM11', TM11_BASE, 12);
  FDma := ADma;
  FTape := ATape;
  FWritable := (FTape = nil) or FTape.Writable;
  Reset;
end;

procedure TTm11.SetStream(Value: TTm11Stream);
begin
  FStream := Value;
  DmaRequest := Value <> tmNone;
end;

procedure TTm11.Reset;
begin
  FClock.CancelOwnedBy(self);
  FMts := 0;
  FMtc := C_READY;
  FMtbrc := 0;
  FMtcma := 0;
  FMtd := 0;
  SetStream(tmNone);
  FBuffer := nil;
  FPosition := 0;
  FRemaining := 0;
  FSpaceLeft := 0;
  UpdateStatus;
end;

{ Bring those status bits up to date that depend on the drive. }
procedure TTm11.UpdateStatus;
begin
  FMts := FMts and not (S_ONLINE or S_START or S_LOCKED or S_READY);
  if FTape <> nil then
  begin
    FMts := FMts or S_ONLINE;
    if FStream = tmNone then
      FMts := FMts or S_READY;
    if FTape.AtStart then
      FMts := FMts or S_START;
    if not FWritable then
      FMts := FMts or S_LOCKED;
  end;
  if FMts and S_ERRORS <> 0 then
    FMtc := FMtc or C_ERROR
  else
    FMtc := FMtc and not C_ERROR;
end;

function TTm11.ReadWord(Offset: longint): longint;
begin
  case Offset of
    MTS:
      begin
        UpdateStatus;
        Result := FMts;
      end;
    MTC:
      begin
        UpdateStatus;
        Result := FMtc;
      end;
    MTBRC: Result := FMtbrc;
    MTCMA: Result := FMtcma;
    MTD: Result := FMtd;
  else
    FMtrd := FMtrd xor &100000;        { a clock bit }
    Result := FMtrd;
  end;
end;

procedure TTm11.WriteWord(Offset, Value: longint);
begin
  case Offset of
    MTC:
      if FMtc and C_READY = 0 then
      begin
        FMts := FMts or S_ILLEGAL;
        UpdateStatus;
      end
      else if Value and C_CLEAR <> 0 then
        Reset
      else
      begin
        FMtc := (FMtc and not C_RW) or (Value and C_RW);
        if Value and C_GO <> 0 then
          Go((Value and C_FUNCTION) shr 1);
        UpdateStatus;
      end;
    MTBRC: FMtbrc := Value;
    MTCMA: FMtcma := Value;
    MTD: FMtd := Value and &377;
  end;
end;

function TTm11.ReadByte(Offset: longint): longint;
begin
  if Offset and not 1 = MTD then
    Result := FMtd
  else
    Result := inherited ReadByte(Offset);
end;

procedure TTm11.WriteByte(Offset, Value: longint);
begin
  if Offset and not 1 = MTD then
    FMtd := Value
  else
    inherited WriteByte(Offset, Value);
end;

procedure TTm11.Go(Func: longint);
begin
  FMtc := FMtc and not C_READY;
  FMts := FMts and not S_ERRORS;
  if (FTape = nil) or (FMtc and C_DRIVE <> 0)
    or ((Func in [FN_WRITE, FN_WRITE_MARK, FN_WRITE_EXTENDED]) and not FWritable) then
  begin
    Finish(S_ILLEGAL);
    exit;
  end;
  FAddress := (FMtc and C_ADDRESS) shl 12 or FMtcma;
  case Func of
    FN_UNLOAD:
      begin
        FTape := nil;
        Finish(0);
      end;
    FN_REWIND:
      begin
        FMts := FMts or S_REWINDING;
        FClock.Schedule(REWIND_CYCLES, self, evRewindDone);
      end;
    FN_WRITE_MARK: FClock.Schedule(RECORD_CYCLES, self, evWriteEof);
    FN_SPACE_FORWARD, FN_SPACE_BACK:
      begin
        FSpaceLeft := &200000 - FMtbrc;
        FSpaceBack := Func = FN_SPACE_BACK;
        FClock.Schedule(RECORD_CYCLES, self, evSpaceStep);
      end;
  else
    FClock.Schedule(RECORD_CYCLES, self, evRecordReady);
  end;
end;

procedure TTm11.HandleEvent(Kind: TEventKind);
begin
  case Kind of
    evRecordReady: RecordReady;
    evSpaceStep: SpaceOne;
    evWriteEof:
      begin
        FTape.WriteMark;
        Finish(0);
      end;
    evRewindDone:
      begin
        FTape.Rewind;
        FMts := FMts and not S_REWINDING;
        Finish(0);
      end;
  end;
end;

procedure TTm11.RecordReady;
var
  Data: TBytes;
  Count: longint;
begin
  Count := &200000 - FMtbrc;
  if (FMtc and C_FUNCTION) shr 1 <> FN_READ then
  begin
    FRemaining := Count;
    FBuffer := nil;
    SetStream(tmWriting);
    exit;
  end;
  case FTape.ReadForward(Data) of
    tsEnd: Finish(S_BAD or S_END);
    tsMark: Finish(S_MARK);
    tsRecord:
      begin
        if length(Data) > Count then
          FMts := FMts or S_LONG;
        FRemaining := Min(length(Data), Count);
        FBuffer := copy(Data, 0, FRemaining);
        FPosition := 0;
        SetStream(tmReading);
        if FRemaining = 0 then
          StreamDone;
      end;
  end;
end;

{ Skip one record. A tape mark and the ends of the tape stop the command. }
procedure TTm11.SpaceOne;
var
  Data: TBytes;
  Step: TTapeStep;
begin
  if FSpaceBack then
    Step := FTape.SpaceBack(Data)
  else
    Step := FTape.ReadForward(Data);
  FMtbrc := (FMtbrc + 1) and &177777;
  dec(FSpaceLeft);
  if Step = tsMark then
    Finish(S_MARK)
  else if Step = tsEnd then
  begin
    if FSpaceBack then
      Finish(0)
    else
      Finish(S_BAD or S_END);
  end
  else if FSpaceLeft > 0 then
    FClock.Schedule(RECORD_CYCLES, self, evSpaceStep)
  else
    Finish(0);
end;

procedure TTm11.StreamDone;
begin
  if FStream = tmWriting then
    FTape.WriteRecord(FBuffer);
  FMtbrc := (FMtbrc + length(FBuffer)) and &177777;
  FMtcma := FAddress and &177777;
  FMtc := (FMtc and not C_ADDRESS) or (FAddress shr 12 and C_ADDRESS);
  Finish(0);
end;

procedure TTm11.Finish(StatusBits: longint);
begin
  FMts := FMts or StatusBits;
  SetStream(tmNone);
  FMtc := FMtc or C_READY;
  Rearm(VECTOR);
  UpdateStatus;
end;

procedure TTm11.Tick;
begin
  try
    if FStream = tmReading then
    begin
      FDma.WriteByte(FAddress, FBuffer[FPosition]);
      inc(FPosition);
    end
    else
      Insert(FDma.ReadByte(FAddress), FBuffer, length(FBuffer));
  except
    on EBusAbort do
    begin
      Finish(S_NO_MEMORY);
      exit;
    end;
  end;
  FAddress := (FAddress + 1) and &777777;
  dec(FRemaining);
  if FRemaining <= 0 then
    StreamDone;
end;

procedure TTm11.GetRequests(var Requests: TInterruptRequests);
begin
  if FMtc and (C_READY or C_IE) = C_READY or C_IE then
    Requests.Add(VECTOR, LEVEL);
end;

procedure TTm11.State(Archive: TStateArchive);
var
  Stream, At: longint;
begin
  Archive.Int('base', Base);
  Archive.Int('mts', FMts);
  Archive.Int('mtc', FMtc);
  Archive.Int('mtbrc', FMtbrc);
  Archive.Int('mtcma', FMtcma);
  Archive.Int('mtd', FMtd);
  Archive.Int('mtrd', FMtrd);
  Stream := ord(FStream);
  Archive.Int('state', Stream);
  SetStream(TTm11Stream(Stream mod 3));
  Archive.Hex('buf', FBuffer);
  Archive.Int('buf_pos', FPosition);
  Archive.Int('remaining', FRemaining);
  Archive.Int('xma', FAddress);
  Archive.Int('space_left', FSpaceLeft);
  Archive.Bool('space_rev', FSpaceBack);
  Archive.Bool('writable', FWritable);
  At := 0;
  if FTape <> nil then
  begin
    Archive.Remark('tape_path', FTape.Path);
    At := FTape.Position;
  end
  else
    Archive.Remark('tape_path', '');
  Archive.Int('tape_pos', At);
  if not Archive.Saving and (FTape <> nil) then
    FTape.Position := At;
end;

end.
