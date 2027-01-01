{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ The deterministic clock and its queue of scheduled events.

  Time is counted in bus cycles. Devices never poll and never look at the host's
  clock: they schedule an event, and the CPU runs the events that are due after
  each instruction. The same input therefore always gives the same run.

  Counterpart of pdp11/system_clock.py. An event is a target and a kind instead
  of a bound method. EventNames has the Python method names, which is how
  snapshots refer to them. }
unit SystemClock;

{$mode objfpc}{$H+}

interface

type
  TEventKind = (evPowerFail, evPump, evTxComplete, evTick, evScan, evTxDone, evService,
    evSeekDone, evHeadsArrived, evRewound, evRecordReady, evWriteEof, evRewindDone,
    evSpaceStep, evReadFrame, evPunchFrame, evCommandReady);

const
  EventNames: array[TEventKind] of string = (
    'power_fail_trap', '_pump', '_tx_complete', '_tick', '_scan', '_tx_done', '_svc',
    '_seek_done', '_heads_arrived', '_rewound', '_record_ready', '_write_eof', '_rewind_done',
    '_space_step', '_read_frame', '_punch_frame', '');

  { The clocks, and looking for input. When nothing else is scheduled, a waiting
    machine is idle. }
  BackgroundEvents = [evPump, evTick, evScan];

type
  TEventTarget = class
    procedure FireEvent(Kind: TEventKind); virtual; abstract;
  end;

  TClockEvent = record
    Due: int64;              { cycle at which it runs }
    Seq: int64;              { order among events that are due together }
    Target: TEventTarget;
    Kind: TEventKind;
  end;

  TSystemClock = class
  private
    FQueue: array of TClockEvent;     { the earliest one is last }
    FCount: integer;
    FNextDue: int64;
    procedure Insert(const Event: TClockEvent);
    procedure Changed;
    procedure RunDueEvents;
  public
    Cycle: int64;                     { bus cycles since power-on }
    Seq: int64;                       { last sequence number given out }
    constructor Create;
    procedure Schedule(AfterCycles: int64; Target: TEventTarget; Kind: TEventKind);
    { Forget the pending events of a device that is being reset. }
    procedure CancelOwnedBy(Target: TEventTarget);
    procedure Advance(Cycles: int64); inline;
    { Pending event number Index, the earliest first }
    function Pending(Index: integer): TClockEvent;
    { For restoring a snapshot }
    procedure Clear;
    procedure Restore(const Event: TClockEvent);
    { Nothing is scheduled except clock ticks and looking for input. }
    function OnlyBackgroundEvents: boolean;
    property Count: integer read FCount;
    { When the next event runs, or a cycle that is never reached }
    property NextDue: int64 read FNextDue;
  end;

implementation

constructor TSystemClock.Create;
begin
  FNextDue := high(int64);
end;

procedure TSystemClock.Changed;
begin
  if FCount = 0 then
    FNextDue := high(int64)
  else
    FNextDue := FQueue[FCount - 1].Due;
end;

procedure TSystemClock.Insert(const Event: TClockEvent);
var
  i: integer;
begin
  if FCount = length(FQueue) then
    SetLength(FQueue, 2 * FCount + 16);
  i := FCount;
  while (i > 0) and ((FQueue[i - 1].Due < Event.Due)
    or ((FQueue[i - 1].Due = Event.Due) and (FQueue[i - 1].Seq < Event.Seq))) do
  begin
    FQueue[i] := FQueue[i - 1];
    dec(i);
  end;
  FQueue[i] := Event;
  inc(FCount);
  Changed;
end;

procedure TSystemClock.Schedule(AfterCycles: int64; Target: TEventTarget; Kind: TEventKind);
var
  Event: TClockEvent;
begin
  inc(Seq);
  Event.Due := Cycle + AfterCycles;
  Event.Seq := Seq;
  Event.Target := Target;
  Event.Kind := Kind;
  Insert(Event);
end;

procedure TSystemClock.CancelOwnedBy(Target: TEventTarget);
var
  i, Kept: integer;
begin
  Kept := 0;
  for i := 0 to FCount - 1 do
    if FQueue[i].Target <> Target then
    begin
      FQueue[Kept] := FQueue[i];
      inc(Kept);
    end;
  FCount := Kept;
  Changed;
end;

procedure TSystemClock.RunDueEvents;
var
  Event: TClockEvent;
begin
  while (FCount > 0) and (FQueue[FCount - 1].Due <= Cycle) do
  begin
    Event := FQueue[FCount - 1];
    dec(FCount);
    Changed;
    Event.Target.FireEvent(Event.Kind);
  end;
end;

procedure TSystemClock.Advance(Cycles: int64);
begin
  inc(Cycle, Cycles);
  if Cycle >= FNextDue then
    RunDueEvents;
end;

function TSystemClock.Pending(Index: integer): TClockEvent;
begin
  Result := FQueue[FCount - 1 - Index];
end;

procedure TSystemClock.Clear;
begin
  FCount := 0;
  Changed;
end;

procedure TSystemClock.Restore(const Event: TClockEvent);
begin
  Insert(Event);
end;

function TSystemClock.OnlyBackgroundEvents: boolean;
var
  i: integer;
begin
  for i := 0 to FCount - 1 do
    if not (FQueue[i].Kind in BackgroundEvents) then
      exit(false);
  Result := true;
end;

end.
