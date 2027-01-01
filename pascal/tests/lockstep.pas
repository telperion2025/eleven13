{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ For pdp11/tests/test_pascal_port.py, which compares this emulator with the Python version.

  The command line is that of eleven13. Each input line is a number of instructions and a
  machine state, as in the core of a snapshot. The answer is one line with the state after
  those instructions. The console is not connected. }
program lockstep;

{$mode objfpc}{$H+}

uses
  SysUtils, fpjson, jsonparser, Options, Terminals, Machine, Snapshot;

type
  TNoTerminal = class(TTerminal)
  protected
    procedure Put(Value: longint); override;
  public
    function Read: longint; override;
  end;

procedure TNoTerminal.Put(Value: longint);
begin
end;

function TNoTerminal.Read: longint;
begin
  Result := NO_BYTE;
end;

var
  Pdp: TMachine;
  Line: string;
  State: TJSONData;
  Steps, i: longint;
begin
  Pdp := TMachine.Create(ParseOptions(CommandLine), TNoTerminal.Create(nil));
  Pdp.Cpu.FastWait := false;
  while not eof do
  begin
    readln(Line);
    Steps := StrToInt(copy(Line, 1, Pos(' ', Line) - 1));
    State := GetJSON(copy(Line, Pos(' ', Line) + 1, length(Line)));
    RestoreState(Pdp, TJSONObject(State));
    State.Free;
    for i := 1 to Steps do
      Pdp.Cpu.Step;
    writeln(StateText(Pdp));
    flush(output);
  end;
end.
