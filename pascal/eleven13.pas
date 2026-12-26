{ eleven13: a DEC PDP-11/03, 11/20, 11/70 and 11/94 emulator.

  This program parses the command line, puts the machine together, and runs it. When the
  PDP-11 halts, or Ctrl-E is pressed, the console monitor or the debugger takes over.
  Only here does the host's time matter: the machine itself counts bus cycles.

  Counterpart of pdp11/main.py. }
program eleven13;

{$mode objfpc}{$H+}

uses
  SysUtils, EmuErrors, Options, Terminals, SystemClock, Machine, BootLoader, Snapshot, Monitor,
  Debugger;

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

{ Run until the user quits. }
procedure RunMachine(Machine: TMachine; Host: THostConsole; const Options: TOptions);
var
  Shell: TMonitor;
  Debug: TDebugger;
  Pacer: TPacer;
  StopCycle, StartCycle: int64;
  StartTime: qword;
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
  repeat
    while not Machine.Board.State.Halted do
    begin
      StartCycle := Machine.Clock.Cycle;
      StopCycle := high(int64);
      if Options.Throttle then
        StopCycle := StartCycle + THROTTLE_ROUND_CYCLES;
      if Debug = nil then
        Machine.Cpu.Run(STEPS_PER_ROUND, StopCycle)
      else if not Debug.RunSupervised(DEBUG_STEPS_PER_ROUND) then
        Machine.Board.State.Halted := true;
      if Options.Throttle then
        Pacer.Pass((Machine.Clock.Cycle - StartCycle) / THROTTLE_CYCLES_PER_MS)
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
