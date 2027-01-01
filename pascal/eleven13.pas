{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ eleven13: a DEC PDP-11/03, 11/20, 11/70 and 11/94 emulator.

  This program parses the command line, puts the machine together, and runs it. When the
  PDP-11 halts, or Ctrl-E is pressed, the console monitor or the debugger takes over.
  Only here does the host's time matter: the machine itself counts bus cycles.

  Counterpart of pdp11/main.py. }
program eleven13;

{$mode objfpc}{$H+}

uses
  SysUtils, EmuErrors, Options, Terminals, SystemClock, CpuState, Board, Machine, BootLoader, Snapshot,
  Monitor, Debugger;

const
  { Instructions between two looks at the keyboard }
  STEPS_PER_ROUND = 50000;
  DEBUG_STEPS_PER_ROUND = 1000;

  { When the PDP-11 waits and only its clocks run, a cycle lasts one microsecond, which makes
    its line clock tick 60 times a second. }
  IDLE_CYCLES_PER_MS = 1000;
  { --throttle: 150 ns for each cycle }
  THROTTLE_CYCLES_PER_MS = 1000 / 0.150;
  THROTTLE_ROUND_CYCLES = 30000;

  { in instructions }
  LONGEST_WAIT_LOOP = 1000;
  { After it was in such a loop. The clock may just have interrupted it. }
  WAITING_ROUNDS = 5;
  WAITING_ROUND_CYCLES = 5000;

type
  { Lets PDP-11 time pass no faster than real time. }
  TPacer = class
  private
    FHost: THostConsole;
    FDue: double;                 { in milliseconds, as GetTickCount64 }
  public
    constructor Create(AHost: THostConsole);
    procedure Pass(Milliseconds: double);
  end;

constructor TPacer.Create(AHost: THostConsole);
begin
  FHost := AHost;
end;

procedure TPacer.Pass(Milliseconds: double);
var
  Time, Left: double;
begin
  Time := GetTickCount64;
  if FDue < Time - 20 then        { far behind: do not try to catch up }
    FDue := Time;
  FDue := FDue + Milliseconds;
  Left := FDue - Time;
  if Left >= 1 then
    FHost.Sleep(trunc(Left));
end;

{ Is the PDP-11 in a loop that only an interrupt can end? RT-11 waits for a key in one, and
  not with a WAIT instruction. It is such a loop if registers and memory become again what
  they were. To compare the memory takes long if there is much. }
function WaitsInLoop(Machine: TMachine; MemoryToo: boolean): boolean;
var
  State: TCpuState;
  Before: array[0..7] of longint;
  Ram: TWordArray;

  { Run until the registers are again as they were. }
  function Returns: boolean;
  var
    Psw, i: longint;
  begin
    Result := false;
    Psw := State.Psw;
    for i := 1 to LONGEST_WAIT_LOOP do
    begin
      Machine.Cpu.Step;
      if State.Halted then
        exit;
      if (State.R[7] = Before[7]) and (State.Psw = Psw)
        and CompareMem(@State.R[0], @Before[0], sizeof(Before)) then
        exit(true);
    end;
  end;

begin
  State := Machine.Board.State;
  if State.Waiting or not Machine.Clock.OnlyBackgroundEvents then
    exit(false);
  Move(State.R[0], Before[0], sizeof(Before));
  if not Returns then
    exit(false);
  if not MemoryToo then
    exit(true);
  Ram := copy(Machine.Board.Ram);
  Result := Returns
    and CompareMem(@Machine.Board.Ram[0], @Ram[0], length(Ram) * sizeof(Ram[0]));
end;

{ Run until the user quits. }
procedure RunMachine(Machine: TMachine; Host: THostConsole; const Options: TOptions);
var
  Shell: TMonitor;
  Debug: TDebugger;
  Pacer: TPacer;
  StopCycle, StartCycle: int64;
  StartTime: qword;
  PacedRounds: integer;
  Rounds: longword;
begin
  Debug := nil;
  if Options.Debug then
  begin
    Debug := TDebugger.Create(Machine, Host);
    Shell := Debug;
  end
  else
    Shell := TMonitor.Create(Machine, Host);
  Pacer := TPacer.Create(Host);
  if Options.PowerFail >= 0 then
    Machine.Clock.Schedule(Options.PowerFail, Machine.Cpu, evPowerFail);
  if Options.PowerRestore >= 0 then
    Machine.Clock.Schedule(Options.PowerRestore, Machine.Cpu, evPowerFail);
  if not Options.MaxSpeed and not Options.Throttle then
    Machine.Cpu.IdleLimit := 2 * IDLE_CYCLES_PER_MS;
  StartTime := GetTickCount64;
  PacedRounds := 0;
  Rounds := 0;
  repeat
    while not Machine.Board.State.Halted do
    begin
      StartCycle := Machine.Clock.Cycle;
      StopCycle := high(int64);
      if Options.Throttle then
        StopCycle := StartCycle + THROTTLE_ROUND_CYCLES
      else if not Options.MaxSpeed and (Debug = nil) then
      begin
        inc(Rounds);
        if WaitsInLoop(Machine, (PacedRounds = 0) or (Rounds mod 50 = 0)) then
          PacedRounds := WAITING_ROUNDS
        else if PacedRounds > 0 then
          dec(PacedRounds);
        if PacedRounds > 0 then
          StopCycle := StartCycle + WAITING_ROUND_CYCLES;
      end;
      if Debug = nil then
        Machine.Cpu.Run(STEPS_PER_ROUND, StopCycle)
      else if not Debug.RunSupervised(DEBUG_STEPS_PER_ROUND) then
        Machine.Board.State.Halted := true;
      if Options.Throttle then
        Pacer.Pass((Machine.Clock.Cycle - StartCycle) / THROTTLE_CYCLES_PER_MS)
      else if PacedRounds > 0 then
      begin
        Pacer.Pass((Machine.Clock.Cycle - StartCycle) / IDLE_CYCLES_PER_MS);
        Machine.Cpu.IdleCycles := 0;
      end
      else if Machine.Cpu.IdleCycles >= Machine.Cpu.IdleLimit then
      begin
        Pacer.Pass(Machine.Cpu.IdleCycles / IDLE_CYCLES_PER_MS);
        Machine.Cpu.IdleCycles := 0;
      end;
      Host.Flush;
      if Host.BreakPressed or Host.HungUp then
        Machine.Board.State.Halted := true;
    end;
    if Host.HungUp or (Shell.Run = mrQuit) then
      break;
    Machine.Board.State.Halted := false;
  until false;
  if Debug <> nil then
    Debug.ReportPerformance((GetTickCount64 - StartTime) / 1000);
  if Options.Save <> '' then
    SaveSnapshot(Machine, Options.Save);
  Pacer.Free;
  Shell.Free;
end;

{ The exit code }
function Main: integer;
var
  Options: TOptions;
  Host: THostConsole;
  Terminal: TTerminal;
  Machine: TMachine;
begin
  Host := nil;
  Machine := nil;
  Result := 0;
  try
    try
      Options := ParseOptions(CommandLine);
      if Options.Help then
      begin
        write(UsageText);
        exit;
      end;
      Host := THostConsole.Create;
      case Options.Console of
        'vt52': Terminal := TVt52.Create(Host);
        'la36': Terminal := TLa36.Create(Host);
        'raw': Terminal := TRawTerminal.Create(Host);
      else
        Terminal := TTerminal.Create(Host);
      end;
      Machine := TMachine.Create(Options, Terminal);
      if Options.Restore <> '' then
        RestoreSnapshot(Machine, Options.Restore)
      else if Options.Boot <> '' then
        BootFrom(Machine.Board, Options.Boot);
      RunMachine(Machine, Host, Options);
    except
      on E: EUserError do
      begin
        if Host <> nil then
          Host.Flush;
        Note(E.Message);
        Result := 2;
      end;
      on E: Exception do
      begin
        if Host <> nil then
          Host.Flush;
        if Machine <> nil then
          Note(CrashDump(Machine, E.Message))
        else
          Note('internal error: ' + E.Message);
        Result := 1;
      end;
    end;
  finally
    Host.Free;
  end;
end;

begin
  halt(Main);
end.
