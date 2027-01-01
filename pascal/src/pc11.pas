{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ PC11 paper tape reader and punch.

    177550 PRS  reader status    <15> error, <12> busy, <7> done,
                                 <6> interrupt enable, <0> go
    177552 PRB  character read   reading it clears done
    177554 PPS  punch status     <15> error, <7> ready, <6> interrupt enable
    177556 PPB  character to punch

  What is punched stays in memory: snapshots contain it, no file does.

  Counterpart of pdp11/devices/pc11.py. }
unit Pc11;

{$mode objfpc}{$H+}

interface

uses SysUtils, SystemClock, Bus, StateIO, DiskImages;

const
  PC11_BASE = &177550;

type
  TPc11 = class(TBusDevice)
  private
    FTape: TPaperTape;
    FPrs, FPrb, FPps, FPpb: longint;
    FPosition: longint;
    FPunched: TBytes;
    procedure ReadFrame;
  protected
    procedure HandleEvent(Kind: TEventKind); override;
  public
    { ATape may be nil: no tape in the reader }
    constructor Create(AClock: TSystemClock; ATape: TPaperTape);
    procedure Reset; override;
    function ReadWord(Offset: longint): longint; override;
    procedure WriteWord(Offset, Value: longint); override;
    function ReadByte(Offset: longint): longint; override;
    procedure WriteByte(Offset, Value: longint); override;
    procedure GetRequests(var Requests: TInterruptRequests); override;
    procedure State(Archive: TStateArchive); override;
  end;

implementation

const
  PRS = 0;
  PRB = 2;
  PPS = 4;
  PPB = 6;

  CSR_ERROR = &100000;
  CSR_BUSY  = &010000;
  CSR_DONE  = &000200;
  CSR_IE    = &000100;
  CSR_GO    = &000001;

  VECTOR_READER = &70;
  VECTOR_PUNCH  = &74;
  LEVEL         = 4;

  FRAME_CYCLES = 1000;

constructor TPc11.Create(AClock: TSystemClock; ATape: TPaperTape);
begin
  inherited Create(AClock, 'PC11', PC11_BASE, 8);
  FTape := ATape;
  Reset;
end;

procedure TPc11.Reset;
begin
  FPrs := 0;
  if FTape = nil then
    FPrs := CSR_ERROR;
  FPrb := 0;
  FPps := CSR_DONE;
  FPosition := 0;
end;

function TPc11.ReadWord(Offset: longint): longint;
begin
  case Offset of
    PRS: Result := FPrs;
    PRB:
      begin
        FPrs := FPrs and not CSR_DONE;
        Result := FPrb;
      end;
    PPS: Result := FPps;
  else
    Result := FPpb;
  end;
end;

procedure TPc11.WriteWord(Offset, Value: longint);
begin
  case Offset of
    PRS:
      begin
        if Value and CSR_GO <> 0 then
        begin
          FPrs := (FPrs and not CSR_DONE) or CSR_BUSY;
          FClock.Schedule(FRAME_CYCLES, self, evReadFrame);
        end;
        FPrs := (FPrs and not CSR_IE) or (Value and CSR_IE);
      end;
    PPS: FPps := (FPps and not CSR_IE) or (Value and CSR_IE);
    PPB:
      begin
        FPpb := Value and &377;
        FPps := FPps and not CSR_DONE;
        FClock.Schedule(FRAME_CYCLES, self, evPunchFrame);
      end;
  end;
end;

function TPc11.ReadByte(Offset: longint): longint;
begin
  if (Offset and 6 = PRB) or (Offset and 6 = PPB) then
    Result := ReadWord(Offset and 6)
  else
    Result := inherited ReadByte(Offset);
end;

procedure TPc11.WriteByte(Offset, Value: longint);
begin
  if (Offset and 6 = PRB) or (Offset and 6 = PPB) then
    WriteWord(Offset and 6, Value)
  else
    inherited WriteByte(Offset, Value);
end;

procedure TPc11.ReadFrame;
begin
  FPrs := (FPrs and not CSR_BUSY) or CSR_DONE;
  if (FTape = nil) or (FPosition >= length(FTape.Data)) then
    FPrs := FPrs or CSR_ERROR
  else
  begin
    FPrb := FTape.Data[FPosition];
    inc(FPosition);
    FPrs := FPrs and not CSR_ERROR;
  end;
  Rearm(VECTOR_READER);
end;

procedure TPc11.HandleEvent(Kind: TEventKind);
begin
  if Kind = evReadFrame then
    ReadFrame
  else
  begin
    Insert(FPpb, FPunched, length(FPunched));
    FPps := FPps or CSR_DONE;
    Rearm(VECTOR_PUNCH);
  end;
end;

procedure TPc11.GetRequests(var Requests: TInterruptRequests);
begin
  if FPrs and (CSR_DONE or CSR_IE) = CSR_DONE or CSR_IE then
    Requests.Add(VECTOR_READER, LEVEL);
  if FPps and (CSR_DONE or CSR_IE) = CSR_DONE or CSR_IE then
    Requests.Add(VECTOR_PUNCH, LEVEL);
end;

procedure TPc11.State(Archive: TStateArchive);
begin
  Archive.Int('base', Base);
  Archive.Int('prs', FPrs);
  Archive.Int('prb', FPrb);
  Archive.Int('pps', FPps);
  Archive.Int('ppb', FPpb);
  Archive.Int('pos', FPosition);
  Archive.Hex('punch', FPunched);
  if FTape <> nil then
    Archive.Remark('image_path', FTape.Path)
  else
    Archive.Remark('image_path', '');
end;

end.
