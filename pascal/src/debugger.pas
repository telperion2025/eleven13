{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ --debug: the console monitor with more commands, at the dbg> prompt.

    b [address]   set or clear a breakpoint; without an address, list them
    w [address]   the same for watchpoints, which stop when a word changes
    s [n]         execute n instructions (octal) and show each one
    r             registers            m   memory management
    i             interrupts           d   devices
    c             disks                p   counters
    S <file>      write a snapshot     ?   help

  Counterpart of pdp11/control/debugger.py. }
unit Debugger;

{$mode objfpc}{$H+}

interface

uses SysUtils, Terminals, Machine, Monitor;

type
  TAddressList = array of longint;

  TWatchpoint = record
    Address: longint;
    Value: longint;                    { before the instruction; -1: nothing answered }
  end;

  TDebugger = class(TMonitor)
  private
    FBreakpoints: TAddressList;
    FWatchpoints: array of TWatchpoint;
    FStartCycle, FInstructions: int64;
    FPerGroup: array[0..15] of int64;  { by opcode bits <15:12> }
    function Peek(Address: longint): longint;
    function AtBreakpoint: boolean;
    { Execute one instruction. False: a watched word has changed. }
    function WatchedStep: boolean;
    procedure ToggleBreakpoint(const Text: string);
    procedure ToggleWatchpoint(const Text: string);
    procedure SingleSteps(Count: longint);
    procedure ShowRegisters;
    procedure ShowMmu;
    procedure ShowInterrupts;
    procedure ShowDevices;
    procedure ShowMedia;
    function Performance: string;
  protected
    function Command(const Line: string): TMonitorResult; override;
  public
    constructor Create(AMachine: TMachine; AHost: THostConsole);
    { Execute up to MaxSteps instructions. False: stopped at a break- or watchpoint. }
    function RunSupervised(MaxSteps: longint): boolean;
    procedure ReportPerformance(Seconds: double);
  end;

{ Registers and the last opcodes, for a report about a bug in the emulator }
function CrashDump(Machine: TMachine; const Reason: string): string;

implementation

uses CpuState, Cpu, Bus, Board, Mmu, Disassembler, Snapshot, EmuErrors;

constructor TDebugger.Create(AMachine: TMachine; AHost: THostConsole);
begin
  inherited Create(AMachine, AHost);
  FPrompt := 'dbg>';
  FStartCycle := AMachine.Clock.Cycle;
end;

{ -- execution ---------------------------------------------------------------------------- }

function TDebugger.Peek(Address: longint): longint;
begin
  try
    Result := FMachine.Board.ExamineWord(Address);
  except
    on EBusAbort do
      Result := -1;
  end;
end;

function TDebugger.AtBreakpoint: boolean;
var
  Address: longint;
begin
  Result := false;
  for Address in FBreakpoints do
    if Address = FMachine.Board.State.R[PC] then
    begin
      PrintLine('breakpoint ' + OctStr(Address, 6));
      exit(true);
    end;
end;

function TDebugger.WatchedStep: boolean;
var
  i, Value: longint;
begin
  Result := true;
  for i := 0 to high(FWatchpoints) do
    FWatchpoints[i].Value := Peek(FWatchpoints[i].Address);
  FMachine.Cpu.Step;
  inc(FInstructions);
  inc(FPerGroup[FMachine.Cpu.Op shr 12]);
  for i := 0 to high(FWatchpoints) do
  begin
    Value := Peek(FWatchpoints[i].Address);
    if (FWatchpoints[i].Value >= 0) and (Value <> FWatchpoints[i].Value) then
    begin
      PrintLine(Format('watchpoint %s: %s -> %s', [OctStr(FWatchpoints[i].Address, 6),
        OctStr(FWatchpoints[i].Value, 6), OctStr(Value and &177777, 6)]));
      exit(false);
    end;
  end;
end;

function TDebugger.RunSupervised(MaxSteps: longint): boolean;
begin
  while (MaxSteps > 0) and not FMachine.Board.State.Halted do
  begin
    dec(MaxSteps);
    if AtBreakpoint or not WatchedStep then
      exit(false);
  end;
  Result := true;
end;

procedure TDebugger.SingleSteps(Count: longint);
var
  Address, Opcode: longint;
begin
  while Count > 0 do
  begin
    dec(Count);
    if FMachine.Board.State.Halted then
    begin
      PrintLine('halted');
      exit;
    end;
    if AtBreakpoint then
      exit;
    Address := FMachine.Board.State.R[PC];
    try
      Opcode := FMachine.Board.ExamineWord(Address, true);
    except
      on EBusAbort do
        Opcode := 0;
    end;
    PrintLine(Format('%s: %s  %s', [OctStr(Address, 6), OctStr(Opcode, 6),
      Disassemble(FMachine.Board, Address)]));
    if not WatchedStep then
      exit;
  end;
end;

{ -- commands ------------------------------------------------------------------------------- }

procedure TDebugger.ToggleBreakpoint(const Text: string);
var
  Address, i: longint;
  Line: string;
begin
  if Text = '' then
  begin
    Line := '';
    for Address in FBreakpoints do
      Line := Line + ' ' + OctStr(Address, 6);
    if Line = '' then
      Line := ' none';
    PrintLine('breakpoints:' + Line);
  end
  else if not ParseAddress(Text, Address) then
    PrintLine('?')
  else
  begin
    for i := 0 to high(FBreakpoints) do
      if FBreakpoints[i] = Address then
      begin
        Delete(FBreakpoints, i, 1);
        PrintLine(Format('breakpoint %s cleared', [OctStr(Address, 6)]));
        exit;
      end;
    Insert(Address, FBreakpoints, length(FBreakpoints));
    PrintLine('breakpoint ' + OctStr(Address, 6));
  end;
end;

procedure TDebugger.ToggleWatchpoint(const Text: string);
var
  Address, i: longint;
  New: TWatchpoint;
  Line: string;
begin
  if Text = '' then
  begin
    Line := '';
    for i := 0 to high(FWatchpoints) do
      Line := Line + ' ' + OctStr(FWatchpoints[i].Address, 6);
    if Line = '' then
      Line := ' none';
    PrintLine('watchpoints:' + Line);
  end
  else if not ParseAddress(Text, Address) then
    PrintLine('?')
  else
  begin
    for i := 0 to high(FWatchpoints) do
      if FWatchpoints[i].Address = Address then
      begin
        Delete(FWatchpoints, i, 1);
        PrintLine(Format('watchpoint %s cleared', [OctStr(Address, 6)]));
        exit;
      end;
    New.Address := Address;
    New.Value := -1;
    Insert(New, FWatchpoints, length(FWatchpoints));
    PrintLine('watchpoint ' + OctStr(Address, 6));
  end;
end;

function TDebugger.Command(const Line: string): TMonitorResult;
var
  Rest: string;
  Count: longint;
begin
  Result := mrStay;
  Rest := Trim(copy(Line, 2, length(Line)));
  { A letter by itself or followed by a space }
  if (Line = '') or not ((length(Line) = 1) or (Line[2] = ' ')) then
    exit(inherited Command(Line));
  case Line[1] of
    'b': ToggleBreakpoint(Rest);
    'w': ToggleWatchpoint(Rest);
    's':
      begin
        Count := 1;
        if (Rest <> '') and not ParseAddress(Rest, Count) then
          PrintLine('?')
        else
          SingleSteps(Count);
      end;
    'r': ShowRegisters;
    'm': ShowMmu;
    'i': ShowInterrupts;
    'd': ShowDevices;
    'c': ShowMedia;
    'p': PrintLine(Performance);
    'S':
      if Rest = '' then
        PrintLine('usage: S <file>')
      else
        try
          SaveSnapshot(FMachine, Rest);
          PrintLine(Format('snapshot saved to %s (cycle %d)', [Rest, FMachine.Clock.Cycle]));
        except
          on E: EUserError do
            PrintLine(E.Message);
        end;
    '?':
      begin
        PrintLine('commands (addresses and numbers are octal):');
        PrintLine('  <address>/ examine   <address>\ deposit   G [address] go   P proceed   Q quit');
        PrintLine('  b [address] breakpoint   w [address] watchpoint   s [n] single steps');
        PrintLine('  r registers   m memory management   i interrupts   d devices   c disks');
        PrintLine('  p counters   S <file> snapshot   ? help');
      end;
  else
    Result := inherited Command(Line);
  end;
end;

function RegisterLine(Board: TSystemBoard): string;
var
  i: integer;
begin
  Result := 'registers:';
  for i := 0 to 7 do
    Result := Result + Format(' R%d=%s', [i, OctStr(Board.State.R[i], 6)]);
end;

procedure TDebugger.ShowRegisters;
const
  Flags: array[0..4] of char = ('C', 'V', 'Z', 'N', 'T');
var
  i: integer;
  Text: string;
begin
  PrintLine(RegisterLine(FMachine.Board));
  with FMachine.Board.State do
  begin
    Text := '';
    for i := 4 downto 0 do
      if Psw shr i and 1 <> 0 then
        Text := Text + Flags[i];
    if Text = '' then
      Text := '-';
    PrintLine(Format('PSW %s (priority %d) flags %s  halted=%s waiting=%s', [OctStr(Psw, 6),
      Psw shr 5 and 7, Text, BoolToStr(Halted, 'yes', 'no'), BoolToStr(Waiting, 'yes', 'no')]));
    if Banked then
      PrintLine(Format('stack pointers of the other modes, K/S/U: %s %s %s',
        [OctStr(Sps[0], 6), OctStr(Sps[1], 6), OctStr(Sps[3], 6)]));
  end;
  PrintLine(Format('cycle %d', [FMachine.Clock.Cycle]));
end;

procedure TDebugger.ShowMmu;
const
  Names: array[0..5] of string = ('K I', 'K D', 'S I', 'S D', 'U I', 'U D');
  First: array[0..5] of longint = (0, 8, 16, 24, 48, 56);
var
  i, Page: integer;
  Text: string;
begin
  if FMachine.Board.Mmu = nil then
  begin
    PrintLine('this machine has no memory management');
    exit;
  end;
  with FMachine.Board.Mmu do
  begin
    PrintLine(Format('MMR0=%s MMR1=%s MMR2=%s MMR3=%s', [OctStr(Registers.Mmr0, 6),
      OctStr(Mmr1, 6), OctStr(Mmr2, 6), OctStr(Registers.Mmr3, 6)]));
    for i := 0 to high(Names) do
    begin
      Text := '  ' + Names[i] + ' PAR/PDR:';
      for Page := First[i] to First[i] + 7 do
        Text := Text + Format(' %s/%s', [OctStr(Registers.Par[Page], 6),
          OctStr(Registers.Pdr[Page], 6)]);
      PrintLine(Text);
    end;
  end;
end;

function RequestText(Device: TBusDevice): string;
var
  Requests: TInterruptRequests;
  i: integer;
begin
  Requests.Count := 0;
  Device.GetRequests(Requests);
  Result := '';
  for i := 0 to Requests.Count - 1 do
    Result := Result + Format(' vector %s BR%d', [OctStr(Requests.Vector[i], 3), Requests.Level[i]]);
end;

procedure TDebugger.ShowInterrupts;
var
  i: integer;
  Text: string;
begin
  PrintLine('interrupts:');
  with FMachine.Board do
  begin
    for i := 0 to Backplane.Count - 1 do
    begin
      Text := RequestText(Backplane[i]);
      if Text <> '' then
        PrintLine(Format('  %s @%s:%s', [Backplane[i].Name, OctStr(Backplane[i].Base, 6), Text]));
    end;
    Backplane.UpdateGrant;
    if Backplane.GrantLevel < 0 then
      PrintLine('  none pending')
    else
    begin
      Text := 'masked';
      if Backplane.GrantLevel > State.Psw shr 5 and 7 then
        Text := 'taken next';
      PrintLine(Format('  granted: vector %s BR%d (priority %d: %s)', [OctStr(Backplane.GrantVector, 3),
        Backplane.GrantLevel, State.Psw shr 5 and 7, Text]));
    end;
  end;
end;

procedure TDebugger.ShowDevices;
var
  i: integer;
  Text: string;
begin
  with FMachine.Board do
  begin
    PrintLine(Format('cycle %d, %d devices:', [FMachine.Clock.Cycle, Backplane.Count]));
    for i := 0 to Backplane.Count - 1 do
      with Backplane[i] do
      begin
        Text := Format('  %s @%s, %d bytes', [Name, OctStr(Base, 6), WindowSize]);
        if DmaRequest then
          Text := Text + ' dma';
        Text := Text + RequestText(Backplane[i]);
        if Statistics <> '' then
          Text := Text + ' ' + Statistics;
        PrintLine(Text);
      end;
  end;
end;

procedure TDebugger.ShowMedia;
var
  i: integer;
  Found: boolean;
begin
  PrintLine('disks:');
  Found := false;
  with FMachine.Board do
    for i := 0 to Backplane.Count - 1 do
      if Backplane[i].MediaDescription <> '' then
      begin
        Found := true;
        PrintLine(Format('  %s: %s', [Backplane[i].Name, Backplane[i].MediaDescription]));
      end;
  if not Found then
    PrintLine('  none');
end;

{ -- counters --------------------------------------------------------------------------------- }

function TDebugger.Performance: string;
var
  Cycles: int64;
  i: integer;
begin
  if FInstructions = 0 then
    exit('no instructions executed');
  Cycles := FMachine.Clock.Cycle - FStartCycle;
  Result := Format('%d instructions in %d bus cycles (%.1f each)',
    [FInstructions, Cycles, Cycles / FInstructions]);
  for i := 0 to 15 do
    if FPerGroup[i] <> 0 then
      Result := Result + Format(#13#10'  opcodes %s0000: %d', [OctStr(i, 2), FPerGroup[i]]);
end;

procedure TDebugger.ReportPerformance(Seconds: double);
begin
  PrintLine(Performance);
  if (FInstructions > 0) and (Seconds > 0) then
    PrintLine(Format('%.0f instructions per second', [FInstructions / Seconds]));
end;

function CrashDump(Machine: TMachine; const Reason: string): string;
var
  i: integer;
begin
  Result := 'internal error: ' + Reason + #13#10 + RegisterLine(Machine.Board)
    + Format(#13#10'PSW %s'#13#10'last opcodes:', [OctStr(Machine.Board.State.Psw, 6)]);
  for i := 0 to Machine.Cpu.RecentOpCount - 1 do
    Result := Result + ' ' + OctStr(Machine.Cpu.RecentOp(i), 6);
  Result := Result + Format(#13#10'cycle %d'#13#10, [Machine.Clock.Cycle]);
end;

end.
