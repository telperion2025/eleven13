{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ RX11 controller with two RX01 diskette drives.

    177170 RXCS  <0> go, <3:1> function, <4> drive, <5> done, <6> interrupt
                 enable, <7> transfer request, <14> initialise, <15> error
    177172 RXDB  data; also sector, track and status, as the function goes on

  There is no DMA. The program moves every byte through RXDB, one at a time, into
  or out of the controller's sector buffer; READ and WRITE move the buffer from or
  to the diskette.

  Counterpart of pdp11/devices/rx11.py. }
unit Rx11;

{$mode objfpc}{$H+}

interface

uses SysUtils, SystemClock, Bus, StateIO, DiskImages;

const
  RX11_BASE = &177170;

type
  { The order matters: snapshots have the number. }
  TRx11State = (rxIdle, rxWantSector, rxWantTrack, rxTransfer, rxFill, rxEmpty,
    rxCommandDone, rxInitDone);

  TRx11 = class(TBusDevice)
  private
    FImages: array[0..1] of TDiskImage;       { nil: no diskette }
    FTracks: array[0..1] of longint;          { where the heads are }
    FCsr, FDbr, FEsr, FEcode: longint;
    FState: TRx11State;
    FBuffer: TBytes;
    FPosition: longint;
    FTrack, FSector: longint;
    function Drive: integer;
    function DriveImage: TDiskImage;
    procedure Finish(StatusFlags, ErrorCode: longint);
    procedure StartFunction;
    procedure TransferSector;
  protected
    procedure HandleEvent(Kind: TEventKind); override;
  public
    constructor Create(AClock: TSystemClock; Image0, Image1: TDiskImage);
    procedure Reset; override;
    function ReadWord(Offset: longint): longint; override;
    procedure WriteWord(Offset, Value: longint); override;
    function ReadByte(Offset: longint): longint; override;
    procedure WriteByte(Offset, Value: longint); override;
    procedure GetRequests(var Requests: TInterruptRequests); override;
    procedure State(Archive: TStateArchive); override;
    function MediaDescription: string; override;
    property BootImage: TDiskImage read FImages[0];
  end;

implementation

const
  RXCS = 0;

  CS_GO       = &000001;
  CS_FUNCTION = &000016;
  CS_DRIVE    = &000020;
  CS_DONE     = &000040;
  CS_IE       = &000100;
  CS_TR       = &000200;
  CS_INIT     = &040000;
  CS_ERROR    = &100000;

  FN_FILL          = 0;
  FN_EMPTY         = 1;
  FN_WRITE         = 2;
  FN_READ          = 3;
  FN_WRITE_DELETED = 6;
  FN_ERROR_CODE    = 7;

  ES_INIT_DONE = &004;
  ES_DELETED   = &100;
  ES_READY     = &200;

  ERROR_NO_DISK    = &010;
  ERROR_BAD_TRACK  = &040;
  ERROR_BAD_SECTOR = &070;
  ERROR_UNATTACHED = &110;

  VECTOR = &264;
  LEVEL  = 5;

  COMMAND_CYCLES  = 100;
  TRACK_CYCLES    = 10;
  TRANSFER_CYCLES = 1;

constructor TRx11.Create(AClock: TSystemClock; Image0, Image1: TDiskImage);
begin
  inherited Create(AClock, 'RX11', RX11_BASE, 4);
  FImages[0] := Image0;
  FImages[1] := Image1;
  Reset;
end;

function TRx11.Drive: integer;
begin
  Result := (FCsr and CS_DRIVE) shr 4;
end;

function TRx11.DriveImage: TDiskImage;
begin
  Result := FImages[Drive];
end;

procedure TRx11.Reset;
begin
  FClock.CancelOwnedBy(self);
  FCsr := 0;
  FDbr := 0;
  FEsr := 0;
  FEcode := 0;
  FState := rxIdle;
  FPosition := 0;
  FBuffer := nil;
  SetLength(FBuffer, RX01_SECTOR);
  FTrack := 0;
  FSector := 0;
  if FImages[0] <> nil then
  begin
    FState := rxInitDone;
    FClock.Schedule(TRACK_CYCLES, self, evService);
  end
  else
    Finish(0, ERROR_NO_DISK);
end;

function TRx11.ReadWord(Offset: longint): longint;
begin
  if Offset = RXCS then
    exit(FCsr and (CS_ERROR or CS_TR or CS_IE or CS_DONE));
  if (FState = rxEmpty) and (FCsr and CS_TR <> 0) then
  begin
    FCsr := FCsr and not CS_TR;
    FClock.Schedule(TRANSFER_CYCLES, self, evService);
  end;
  Result := FDbr;
end;

procedure TRx11.StartFunction;
begin
  FPosition := 0;
  case (FCsr and CS_FUNCTION) shr 1 of
    FN_FILL:
      begin
        FState := rxFill;
        FCsr := FCsr or CS_TR;
      end;
    FN_EMPTY:
      begin
        FState := rxEmpty;
        FClock.Schedule(TRANSFER_CYCLES, self, evService);
      end;
    FN_READ, FN_WRITE, FN_WRITE_DELETED:
      begin
        FState := rxWantSector;
        FCsr := FCsr or CS_TR;
        FEsr := FEsr and ES_INIT_DONE;
      end;
  else                                      { read status, read error code }
    FState := rxCommandDone;
    FClock.Schedule(COMMAND_CYCLES, self, evService);
  end;
end;

procedure TRx11.WriteWord(Offset, Value: longint);
begin
  if Offset <> RXCS then
  begin
    FDbr := Value and &377;
    if not (FState in [rxIdle, rxEmpty]) then
    begin
      FCsr := FCsr and not CS_TR;
      FClock.Schedule(TRANSFER_CYCLES, self, evService);
    end;
  end
  else if Value and CS_INIT <> 0 then
    Reset
  else if (Value and CS_GO <> 0) and (FState = rxIdle) then
  begin
    FCsr := Value and (CS_IE or CS_DRIVE or CS_FUNCTION);
    StartFunction;
  end
  else
    FCsr := (FCsr and not CS_IE) or (Value and CS_IE);
end;

function TRx11.ReadByte(Offset: longint): longint;
begin
  if Offset < 2 then
    Result := inherited ReadByte(Offset)
  else
    Result := ReadWord(2);
end;

procedure TRx11.WriteByte(Offset, Value: longint);
begin
  if Offset < 2 then
    inherited WriteByte(Offset, Value)
  else
    WriteWord(2, Value);
end;

{ The next step of the function in progress }
procedure TRx11.HandleEvent(Kind: TEventKind);
begin
  case FState of
    rxFill:
      begin
        FBuffer[FPosition] := FDbr;
        inc(FPosition);
        if FPosition < RX01_SECTOR then
          FCsr := FCsr or CS_TR
        else
          Finish(0, 0);
      end;
    rxEmpty:
      if FPosition >= RX01_SECTOR then
        Finish(0, 0)
      else
      begin
        FDbr := FBuffer[FPosition];
        inc(FPosition);
        FCsr := FCsr or CS_TR;
      end;
    rxWantSector:
      begin
        FSector := FDbr and &177;
        FCsr := FCsr or CS_TR;
        FState := rxWantTrack;
      end;
    rxWantTrack:
      begin
        FTrack := FDbr;
        FState := rxTransfer;
        FClock.Schedule(TRACK_CYCLES * abs(FTrack - FTracks[Drive]), self, evService);
      end;
    rxTransfer: TransferSector;
    rxCommandDone:
      if (FCsr and CS_FUNCTION) shr 1 = FN_ERROR_CODE then
      begin
        FDbr := FEcode;
        Finish(0, -1);
      end
      else
        Finish(0, 0);
    rxInitDone:
      begin
        FTracks[0] := 1;
        FBuffer := DriveImage.ReadSector(RX01_SECTORS_PER_TRACK);
        Finish(ES_INIT_DONE, 0);
      end;
  end;
end;

procedure TRx11.TransferSector;
var
  Sector, Func: longint;
begin
  if DriveImage = nil then
    Finish(0, ERROR_UNATTACHED)
  else if FTrack >= RX01_TRACKS then
    Finish(0, ERROR_BAD_TRACK)
  else if (FSector = 0) or (FSector > RX01_SECTORS_PER_TRACK) then
    Finish(0, ERROR_BAD_SECTOR)
  else
  begin
    FTracks[Drive] := FTrack;
    Sector := FTrack * RX01_SECTORS_PER_TRACK + FSector - 1;    { sectors count from 1 }
    Func := (FCsr and CS_FUNCTION) shr 1;
    if Func = FN_WRITE_DELETED then
      FEsr := FEsr or ES_DELETED;
    if Func = FN_READ then
      FBuffer := DriveImage.ReadSector(Sector)
    else
      DriveImage.WriteSector(Sector, FBuffer);
    Finish(0, 0);
  end;
end;

{ ErrorCode < 0: keep the old one. }
procedure TRx11.Finish(StatusFlags, ErrorCode: longint);
begin
  FState := rxIdle;
  FCsr := FCsr or CS_DONE;
  Rearm(VECTOR);
  FEsr := (FEsr or StatusFlags) and not ES_READY;
  if DriveImage <> nil then
    FEsr := FEsr or ES_READY;
  if ErrorCode > 0 then
    FCsr := FCsr or CS_ERROR;
  if ErrorCode >= 0 then
    FEcode := ErrorCode;
  FDbr := FEsr and &377;
end;

procedure TRx11.GetRequests(var Requests: TInterruptRequests);
begin
  if FCsr and (CS_DONE or CS_IE) = CS_DONE or CS_IE then
    Requests.Add(VECTOR, LEVEL);
end;

procedure TRx11.State(Archive: TStateArchive);
var
  StateNumber: longint;
  Writable: boolean;
  Paths: array[0..1] of string;
  i: integer;
begin
  Archive.Int('base', Base);
  Archive.Int('csr', FCsr);
  Archive.Int('dbr', FDbr);
  Archive.Int('esr', FEsr);
  Archive.Int('ecode', FEcode);
  StateNumber := ord(FState);
  Archive.Int('state', StateNumber);
  FState := TRx11State(StateNumber and 7);
  Archive.Int('bptr', FPosition);
  Archive.Ints('tracks', FTracks);
  Archive.Hex('buf', FBuffer);
  Writable := true;
  Archive.Bool('writable', Writable);
  for i := 0 to 1 do
  begin
    Paths[i] := '';
    if FImages[i] <> nil then
      Paths[i] := FImages[i].Path;
  end;
  Archive.RemarkList('image_paths', Paths);
end;

function TRx11.MediaDescription: string;
begin
  Result := '';
  if DriveImage <> nil then
    Result := DriveImage.Description;
end;

end.
