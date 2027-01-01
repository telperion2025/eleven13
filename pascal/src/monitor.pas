{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ The console monitor: what the @ prompt offers when the PDP-11 has halted. Addresses and
  values are octal.

    <address>/    examine a word           <empty line>  examine the same one again
    <address>\    deposit: asks for the new value
    G [address]   go, from there or from the last address examined
    P             proceed from where the program stopped
    Q             leave the emulator

  Counterpart of pdp11/control/front_panel.py. P is new. }
unit Monitor;

{$mode objfpc}{$H+}

interface

uses Terminals, Machine;

type
  TMonitorResult = (mrStay, mrGo, mrQuit);

  TMonitor = class
  private
    FHost: THostConsole;
    FCurrent: longint;                 { last address }
    { False: the input has ended. }
    function ReadLine(out Line: string): boolean;
    procedure ShowWord(Address: longint);
  protected
    FMachine: TMachine;
    FPrompt: string;
    function ParseAddress(const Text: string; out Address: longint): boolean;
    procedure Print(const Text: string);
    procedure PrintLine(const Text: string);
    { One command line. mrStay: ask for the next one. }
    function Command(const Line: string): TMonitorResult; virtual;
  public
    constructor Create(AMachine: TMachine; AHost: THostConsole);
    { Command after command, until mrGo or mrQuit }
    function Run: TMonitorResult;
  end;

implementation

uses SysUtils, CpuState, Bus, Options;

const
  LF        = 10;
  CR        = 13;
  BACKSPACE = 8;
  DEL       = 127;

constructor TMonitor.Create(AMachine: TMachine; AHost: THostConsole);
begin
  FMachine := AMachine;
  FHost := AHost;
  FPrompt := '@';
end;

procedure TMonitor.Print(const Text: string);
var
  c: char;
begin
  for c in Text do
    FHost.Write(ord(c));
end;

procedure TMonitor.PrintLine(const Text: string);
begin
  Print(Text + #13#10);
end;

{ At a terminal, which is in raw mode, the echo is ours to do. }
function TMonitor.ReadLine(out Line: string): boolean;
var
  Key: longint;
begin
  Line := '';
  while true do
  begin
    Key := FHost.ReadWait;
    case Key of
      NO_BYTE: exit(false);
      CR, LF:
        begin
          if FHost.IsTty then
            Print(#13#10);
          exit(true);
        end;
      BACKSPACE, DEL:
        if Line <> '' then
        begin
          SetLength(Line, length(Line) - 1);
          if FHost.IsTty then
            Print(#8' '#8);
        end;
      32..126:
        begin
          Line := Line + chr(Key);
          if FHost.IsTty then
            FHost.Write(Key);
        end;
    end;
  end;
end;

function TMonitor.ParseAddress(const Text: string; out Address: longint): boolean;
var
  Value: int64;
begin
  Result := TryOctal(Text, Value);
  Address := Value and &177777;
end;

function TMonitor.Run: TMonitorResult;
var
  Line: string;
begin
  if FHost.IsTty then
    PrintLine('');                   { the guest may have stopped in the middle of a line }
  { The 11/70 and the J-11 show where they stopped. }
  if FMachine.Board.Profile.HasMmu then
    PrintLine('^' + OctStr(FMachine.Board.State.R[PC], 6));
  repeat
    Print(FPrompt);
    if not ReadLine(Line) then
      exit(mrQuit);
    Result := Command(Trim(Line));
  until Result <> mrStay;
end;

procedure TMonitor.ShowWord(Address: longint);
begin
  FCurrent := Address;
  try
    PrintLine(OctStr(Address, 6) + '/ ' + OctStr(FMachine.Board.ExamineWord(Address), 6));
  except
    on EBusAbort do
      PrintLine('?');
  end;
end;

function TMonitor.Command(const Line: string): TMonitorResult;
var
  Address, Value: longint;
  Body, Reply: string;
begin
  Result := mrStay;
  if Line = '' then
    ShowWord(FCurrent)
  else if UpperCase(Line) = 'Q' then
    Result := mrQuit
  else if UpperCase(Line) = 'P' then
    Result := mrGo
  else if UpperCase(Line)[1] = 'G' then
  begin
    Address := FCurrent;
    Body := Trim(copy(Line, 2, length(Line)));
    if (Body <> '') and not ParseAddress(Body, Address) then
      PrintLine('?')
    else
    begin
      FMachine.Board.State.R[PC] := Address;
      Result := mrGo;
    end;
  end
  else
  begin
    Body := copy(Line, 1, length(Line) - 1);
    if not (Line[length(Line)] in ['/', '\']) or not ParseAddress(Body, Address) then
      PrintLine('?')
    else if Line[length(Line)] = '/' then
      ShowWord(Address)
    else
    begin
      FCurrent := Address;
      Print(FPrompt);
      if not ReadLine(Reply) then
        exit(mrQuit);
      if not ParseAddress(Reply, Value) then
        PrintLine('?')
      else
        try
          FMachine.Board.WriteWord(Address, Value);
          PrintLine(OctStr(Address, 6) + '/ ' + OctStr(Value, 6));
        except
          on EBusAbort do
            PrintLine('?');
        end;
    end;
  end;
end;

end.
