{ DL11 serial line: the console, at 177560.

    177560 RCSR  receiver status      <7> done, <6> interrupt enable
    177562 RBUF  received character   reading it clears done
    177564 XCSR  transmitter status   <7> ready, <6> interrupt enable
    177566 XBUF  character to send

  Counterpart of pdp11/devices/dl11.py. }
unit Dl11;

{$mode objfpc}{$H+}

interface

uses SystemClock, Bus, StateIO, Terminals;

const
  DL11_BASE = &177560;

type
  TDl11 = class(TBusDevice)
  private
    FTerminal: TTerminal;
    FReceived, FSending: longint;
    FRxDone, FRxIe, FTxDone, FTxIe: boolean;
    procedure PollInput;
  protected
    procedure HandleEvent(Kind: TEventKind); override;
  public
    constructor Create(AClock: TSystemClock; ATerminal: TTerminal);
    procedure Reset; override;
    function ReadWord(Offset: longint): longint; override;
    procedure WriteWord(Offset, Value: longint); override;
    procedure WriteByte(Offset, Value: longint); override;
    procedure GetRequests(var Requests: TInterruptRequests); override;
    procedure State(Archive: TStateArchive); override;
  end;

implementation

const
  RCSR = 0;
  RBUF = 2;
  XCSR = 4;
  XBUF = 6;

  CSR_DONE = &200;
  CSR_IE   = &100;

  VECTOR_RX = &60;
  VECTOR_TX = &64;
  LEVEL     = 4;

  TX_CYCLES   = &1000;
  POLL_CYCLES = &15000;       { about the time of a character at 9600 baud }

constructor TDl11.Create(AClock: TSystemClock; ATerminal: TTerminal);
begin
  inherited Create(AClock, 'DL11', DL11_BASE, 8);
  FTerminal := ATerminal;
  Reset;
end;

procedure TDl11.Reset;
begin
  FTxDone := true;
  FRxDone := false;
  FRxIe := false;
  FTxIe := false;
  FClock.CancelOwnedBy(self);
  FClock.Schedule(POLL_CYCLES, self, evPump);
end;

procedure TDl11.PollInput;
var
  Key: longint;
begin
  if not FRxDone then
  begin
    Key := FTerminal.Read;
    if Key <> NO_BYTE then
    begin
      FReceived := Key;
      FRxDone := true;
      Rearm(VECTOR_RX);
    end;
  end;
  FClock.Schedule(POLL_CYCLES, self, evPump);
end;

procedure TDl11.HandleEvent(Kind: TEventKind);
begin
  if Kind = evPump then
    PollInput
  else
  begin
    FTerminal.Write(FSending);
    FTxDone := true;
    Rearm(VECTOR_TX);
  end;
end;

function StatusBits(Done, Ie: boolean): longint;
begin
  Result := 0;
  if Done then
    Result := CSR_DONE;
  if Ie then
    Result := Result or CSR_IE;
end;

function TDl11.ReadWord(Offset: longint): longint;
begin
  case Offset of
    RCSR: Result := StatusBits(FRxDone, FRxIe);
    RBUF:
      begin
        Result := FReceived;
        FRxDone := false;
      end;
    XCSR: Result := StatusBits(FTxDone, FTxIe);
  else
    Result := 0;
  end;
end;

procedure TDl11.WriteWord(Offset, Value: longint);
begin
  case Offset of
    RCSR: FRxIe := Value and CSR_IE <> 0;
    XCSR: FTxIe := Value and CSR_IE <> 0;
    XBUF:
      begin
        FTxDone := false;
        FSending := Value and &377;
        FClock.Schedule(TX_CYCLES, self, evTxComplete);
      end;
  end;
end;

procedure TDl11.WriteByte(Offset, Value: longint);
begin
  if odd(Offset) then
    WriteWord(Offset - 1, Value shl 8)
  else
    WriteWord(Offset, Value);
end;

procedure TDl11.GetRequests(var Requests: TInterruptRequests);
begin
  if FRxDone and FRxIe then
    Requests.Add(VECTOR_RX, LEVEL);
  if FTxDone and FTxIe then
    Requests.Add(VECTOR_TX, LEVEL);
end;

procedure TDl11.State(Archive: TStateArchive);
begin
  Archive.Int('base', Base);
  Archive.Int('rxbuf', FReceived);
  Archive.Bool('rx_done', FRxDone);
  Archive.Bool('rx_ie', FRxIe);
  Archive.Bool('tx_done', FTxDone);
  Archive.Bool('tx_ie', FTxIe);
  Archive.Int('tx_byte', FSending);
end;

end.
