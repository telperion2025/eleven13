{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ The clocks: KW11-L (line frequency, 177546) and KW11-P (programmable, 172540).

  KW11-L: one register, <7> done, <6> interrupt enable. It ticks 60 times a
  second, taking a bus cycle as a microsecond.

  KW11-P:
    172540 CSR  <0> go, <2:1> rate, <3> repeat, <4> count up, <5> single count,
                <6> interrupt enable, <7> done, <15> error. Reading it clears
                done and error.
    172542 CSB  the interval, as a number of counts
    172544 CNT  the counter

  Counterpart of pdp11/devices/kw11l.py and kw11p.py. }
unit Kw11;

{$mode objfpc}{$H+}

interface

uses SystemClock, Bus, StateIO;

const
  KW11L_BASE = &177546;
  KW11P_BASE = &172540;

type
  TKw11L = class(TBusDevice)
  private
    FDone, FIe: boolean;
    FTicks: longint;
  protected
    procedure HandleEvent(Kind: TEventKind); override;
  public
    constructor Create(AClock: TSystemClock);
    procedure Reset; override;
    function ReadWord(Offset: longint): longint; override;
    procedure WriteWord(Offset, Value: longint); override;
    procedure WriteByte(Offset, Value: longint); override;
    procedure GetRequests(var Requests: TInterruptRequests); override;
    procedure State(Archive: TStateArchive); override;
  end;

  TKw11P = class(TBusDevice)
  private
    FCsr, FCsb: longint;
    FCounter: longint;          { while stopped }
    FDue: int64;                { while running: when the counter reaches zero }
    FRunning: boolean;
    function CyclesPerCount: longint;
    function Interval: int64;
    procedure Start;
    procedure ReachedZero;
  protected
    procedure HandleEvent(Kind: TEventKind); override;
  public
    constructor Create(AClock: TSystemClock);
    procedure Reset; override;
    function ReadWord(Offset: longint): longint; override;
    procedure WriteWord(Offset, Value: longint); override;
    procedure WriteByte(Offset, Value: longint); override;
    procedure GetRequests(var Requests: TInterruptRequests); override;
    procedure State(Archive: TStateArchive); override;
  end;

implementation

const
  CSR_DONE = &200;
  CSR_IE   = &100;
  LEVEL    = 6;

{ -- KW11-L ------------------------------------------------------------------------ }

const
  VECTOR_L    = &100;
  TICK_CYCLES = 16667;

constructor TKw11L.Create(AClock: TSystemClock);
begin
  inherited Create(AClock, 'KW11L', KW11L_BASE, 2);
  Reset;
end;

procedure TKw11L.Reset;
begin
  FDone := false;
  FIe := false;
  FClock.CancelOwnedBy(self);
  FClock.Schedule(TICK_CYCLES, self, evTick);
end;

procedure TKw11L.HandleEvent(Kind: TEventKind);
begin
  inc(FTicks);
  FDone := true;
  Rearm(VECTOR_L);             { every tick interrupts, whether done was seen or not }
  FClock.Schedule(TICK_CYCLES, self, evTick);
end;

function TKw11L.ReadWord(Offset: longint): longint;
begin
  Result := 0;
  if FDone then
    Result := CSR_DONE;
  if FIe then
    Result := Result or CSR_IE;
end;

procedure TKw11L.WriteWord(Offset, Value: longint);
begin
  FIe := Value and CSR_IE <> 0;
  if Value and CSR_DONE = 0 then
    FDone := false;
end;

procedure TKw11L.WriteByte(Offset, Value: longint);
begin
  if not odd(Offset) then
    WriteWord(0, Value);
end;

procedure TKw11L.GetRequests(var Requests: TInterruptRequests);
begin
  if FDone and FIe then
    Requests.Add(VECTOR_L, LEVEL);
end;

procedure TKw11L.State(Archive: TStateArchive);
begin
  Archive.Int('base', Base);
  Archive.Bool('done', FDone);
  Archive.Bool('ie', FIe);
  Archive.Int('ticks', FTicks);
end;

{ -- KW11-P ------------------------------------------------------------------------ }

const
  CSR = 0;
  CSB = 2;
  CNT = 4;

  P_GO     = &1;
  P_RATE   = &6;
  P_REPEAT = &10;
  P_UP     = &20;
  P_FIX    = &40;
  P_ERROR  = &100000;
  P_WRITABLE = &137;

  VECTOR_P = &104;

constructor TKw11P.Create(AClock: TSystemClock);
begin
  inherited Create(AClock, 'KW11P', KW11P_BASE, 6);
end;

procedure TKw11P.Reset;
begin
  FCsr := 0;
  FCsb := 0;
  FCounter := 0;
  FDue := 0;
  FRunning := false;
end;

function TKw11P.CyclesPerCount: longint;
const
  { 100 kHz, 10 kHz, line frequency, 10 Hz }
  Rates: array[0..3] of longint = (10, 547, 16667, 166670);
begin
  Result := Rates[(FCsr and P_RATE) shr 1];
end;

function TKw11P.Interval: int64;
begin
  Result := FCsb;
  if FCsr and P_UP <> 0 then
    Result := (&200000 - FCsb) and &177777;
  if Result = 0 then
    Result := &200000;
  Result := Result * CyclesPerCount;
end;

procedure TKw11P.Start;
var
  Delay: int64;
begin
  FRunning := true;
  Delay := Interval;
  FDue := FClock.Cycle + Delay;
  FClock.Schedule(Delay, self, evTick);
end;

procedure TKw11P.ReachedZero;
begin
  if FCsr and CSR_DONE <> 0 then
    FCsr := FCsr or P_ERROR;               { nobody saw the last one }
  FCsr := FCsr or CSR_DONE;
  Rearm(VECTOR_P);
  if FCsr and P_REPEAT <> 0 then
    Start
  else
  begin
    FCsb := 0;
    FCsr := FCsr and not P_GO;
    FRunning := false;
  end;
end;

procedure TKw11P.HandleEvent(Kind: TEventKind);
begin
  ReachedZero;
end;

function TKw11P.ReadWord(Offset: longint): longint;
begin
  case Offset of
    CSR:
      begin
        Result := FCsr;
        FCsr := FCsr and not (P_ERROR or CSR_DONE);
      end;
    CNT:
      if FRunning then
      begin
        Result := (FDue - FClock.Cycle) div CyclesPerCount;
        if FCsr and P_UP <> 0 then
          Result := &200000 - Result;
        Result := Result and &177777;
      end
      else
        Result := FCounter;
  else
    Result := 0;
  end;
end;

procedure TKw11P.WriteWord(Offset, Value: longint);
var
  Old: longint;
begin
  case Offset of
    CSR:
      begin
        Old := FCsr;
        FCsr := Value and P_WRITABLE;
        if FCsr and P_GO = 0 then
        begin
          FRunning := false;
          if Value and P_FIX <> 0 then
          begin
            if FCsr and P_UP <> 0 then
              FCounter := (FCounter + 1) and &177777
            else
              FCounter := (FCounter - 1) and &177777;
            if FCounter = 0 then
              ReachedZero;
          end;
        end
        else if (Old and P_GO = 0) or ((FCsr xor Old) and P_RATE <> 0) then
          Start;
      end;
    CSB:
      begin
        FCsb := Value;
        if FRunning then
          Start
        else
          FCounter := Value;
        FCsr := FCsr and not (P_ERROR or CSR_DONE);
      end;
  end;
end;

{ Only the low bytes can be written on their own, and they clear the high ones. }
procedure TKw11P.WriteByte(Offset, Value: longint);
begin
  if not odd(Offset) then
    WriteWord(Offset, Value);
end;

procedure TKw11P.GetRequests(var Requests: TInterruptRequests);
begin
  if FCsr and (CSR_DONE or CSR_IE) = CSR_DONE or CSR_IE then
    Requests.Add(VECTOR_P, LEVEL);
end;

procedure TKw11P.State(Archive: TStateArchive);
begin
  Archive.Int('base', Base);
  Archive.Int('csr', FCsr);
  Archive.Int('csb', FCsb);
  Archive.Int('ctr', FCounter);
  Archive.Long('due', FDue);
  Archive.Bool('running', FRunning);
end;

end.
