{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ DZ11: eight serial lines, at 160100. Nothing is connected to them: software finds
  the device and can use it, but no line receives anything, and what is sent is
  dropped.

    160100 CSR   <3> maintenance, <4> clear, <5> scan enable, <6> receive interrupt
                 enable, <7> receive done, <12> silo alarm enable, <13> silo alarm,
                 <14> transmit interrupt enable, <15> transmit ready
    160102 RBUF  received character (read), line parameters (write)
    160104 TCR   lines that may send
    160106 MSR   modem status (read), TDR: character to send (write)

  Counterpart of pdp11/devices/dz11.py. }
unit Dz11;

{$mode objfpc}{$H+}

interface

uses SystemClock, Bus, StateIO;

const
  DZ11_BASE = &160100;
  DZ11_VECTOR = &300;          { receiver; the transmitter's is 4 higher }

type
  TDz11 = class(TBusDevice)
  private
    FLevel, FVector: longint;
    FCsr, FRbuf, FLpr, FTcr, FMsr, FTdr: longint;
    FSilo: specialize TArray<longint>;
    FSending, FSendingLine: longint;
    function SelectedLine: longint;
  protected
    procedure HandleEvent(Kind: TEventKind); override;
  public
    constructor Create(AClock: TSystemClock; ALevel: longint;
      AVector: longint = DZ11_VECTOR);
    procedure Reset; override;
    function ReadWord(Offset: longint): longint; override;
    procedure WriteWord(Offset, Value: longint); override;
    procedure GetRequests(var Requests: TInterruptRequests); override;
    procedure State(Archive: TStateArchive); override;
  end;

implementation

const
  CSR  = 0;
  RBUF = 2;
  TCR  = 4;
  TDR  = 6;

  CSR_CLEAR = &000020;
  CSR_SCAN  = &000040;
  CSR_RIE   = &000100;
  CSR_RDONE = &000200;
  CSR_LINE  = &001700;
  CSR_SAE   = &010000;
  CSR_ALARM = &020000;
  CSR_TIE   = &040000;
  CSR_TRDY  = &100000;
  CSR_RW    = CSR_SCAN or CSR_RIE or CSR_SAE or CSR_TIE;

  TX_CYCLES   = &1000;
  SCAN_CYCLES = &310;

constructor TDz11.Create(AClock: TSystemClock; ALevel, AVector: longint);
begin
  inherited Create(AClock, 'DZ11', DZ11_BASE, 8);
  FLevel := ALevel;
  FVector := AVector;
  Reset;
end;

procedure TDz11.Reset;
begin
  FCsr := CSR_TRDY;
  FRbuf := 0;
  FSilo := nil;
  FClock.Schedule(SCAN_CYCLES, self, evScan);
end;

function TDz11.SelectedLine: longint;
begin
  Result := (FCsr and CSR_LINE) shr 8;
end;

procedure TDz11.HandleEvent(Kind: TEventKind);
begin
  if Kind = evScan then
    FClock.Schedule(SCAN_CYCLES, self, evScan)
  else
  begin
    FCsr := FCsr or CSR_TRDY;
    Rearm(FVector + 4);
  end;
end;

function TDz11.ReadWord(Offset: longint): longint;
begin
  case Offset of
    CSR: Result := FCsr;
    RBUF:
      begin
        FCsr := FCsr and not CSR_ALARM;
        FRbuf := 0;
        if FSilo <> nil then
        begin
          FRbuf := FSilo[0];
          Delete(FSilo, 0, 1);
        end;
        if length(FSilo) = 0 then
          FCsr := FCsr and not CSR_RDONE;
        Result := FRbuf;
      end;
    TCR: Result := FTcr;
  else
    Result := FMsr;
  end;
end;

procedure TDz11.WriteWord(Offset, Value: longint);
begin
  case Offset of
    CSR:
      if Value and CSR_CLEAR <> 0 then
        Reset
      else
      begin
        FCsr := (FCsr and not CSR_RW) or (Value and CSR_RW);
        if Value and CSR_SCAN = 0 then
          FCsr := FCsr and not (CSR_ALARM or CSR_RDONE or CSR_TRDY);
      end;
    RBUF: FLpr := Value;
    TCR:
      begin
        FTcr := Value;
        if Value and (1 shl SelectedLine) = 0 then
          FCsr := FCsr and not CSR_TRDY;
      end;
    TDR:
      begin
        FTdr := Value;
        if FCsr and CSR_SCAN <> 0 then
        begin
          FSendingLine := SelectedLine;
          FSending := Value and &377;
          FCsr := FCsr and not CSR_TRDY;
          FClock.Schedule(TX_CYCLES, self, evTxDone);
        end;
      end;
  end;
end;

procedure TDz11.GetRequests(var Requests: TInterruptRequests);
begin
  if (FCsr and CSR_RIE <> 0) and ((FCsr and CSR_RDONE <> 0)
    or (FCsr and (CSR_SAE or CSR_ALARM) = CSR_SAE or CSR_ALARM)) then
    Requests.Add(FVector, FLevel);
  if FCsr and (CSR_TIE or CSR_TRDY) = CSR_TIE or CSR_TRDY then
    Requests.Add(FVector + 4, FLevel);
end;

procedure TDz11.State(Archive: TStateArchive);
begin
  Archive.Int('base', Base);
  Archive.Int('br_level', FLevel);
  Archive.Int('csr', FCsr);
  Archive.Int('rbuf', FRbuf);
  Archive.Int('lpr', FLpr);
  Archive.Int('tcr', FTcr);
  Archive.Int('msr', FMsr);
  Archive.Int('tdr', FTdr);
  Archive.IntList('silo', FSilo);
  Archive.Int('tx_byte', FSending);
  Archive.Int('tx_line', FSendingLine);
end;

end.
