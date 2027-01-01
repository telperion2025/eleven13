{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ The two kinds of error that reach the user. A failed bus access inside the
  emulated machine is a third kind: EBusAbort, in unit Bus.

  Counterpart of pdp11/errors.py. }
unit EmuErrors;

{$mode objfpc}{$H+}

interface

uses SysUtils;

type
  { Something the user can put right: a wrong option, an unusable file }
  EUserError = class(Exception);
  { A bug in the emulator: something that cannot happen has happened }
  EEmulationError = class(Exception);

{ A progress message on standard error }
procedure Note(const Text: string);

implementation

procedure Note(const Text: string);
begin
  { CR as well: the terminal may be in raw mode }
  write(StdErr, 'eleven13: ', Text, #13#10);
  flush(StdErr);
end;

end.
