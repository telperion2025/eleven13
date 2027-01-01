{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ The host's keyboard and screen, and the terminals that the guest sees.

  THostConsole owns standard input and output. When input is a terminal it is
  put into raw mode, so that every key goes to the guest, Ctrl-C included. The
  one exception is Ctrl-E, the BREAK key: it stops the PDP-11.

  TTerminal and its descendants stand between the console's serial line and the
  host. The PDP-11's terminals are 7-bit devices, and so are these.

  Counterpart of pdp11/graphics/ (terminal.py, vt100.py, la36.py,
  render_backend.py). }
unit Terminals;

{$mode objfpc}{$H+}

interface

uses SysUtils;

const
  NO_BYTE  = -1;
  KEY_BREAK = 5;         { Ctrl-E }

type
  THostConsole = class
  private
    FInput: array[0..16383] of byte;      { ring }
    FHead, FCount: integer;
    FEof: boolean;
    FBreak: boolean;
    FIsTty: boolean;
    FOutput: array[0..4095] of byte;
    FOutputCount: integer;
    procedure Fill(TimeoutMs: integer);
  public
    constructor Create;
    destructor Destroy; override;
    { The next byte of input, or NO_BYTE when there is none yet }
    function Read: longint;
    { The same, but waits for one. NO_BYTE: the input has ended. }
    function ReadWait: longint;
    procedure Write(Value: longint);
    procedure Flush;
    { Sleep, but only until a key is pressed. }
    procedure Sleep(Milliseconds: integer);
    { BREAK has been pressed since the last call. }
    function BreakPressed: boolean;
    { The terminal has gone: its window was closed. }
    function HungUp: boolean;
    property IsTty: boolean read FIsTty;
  end;

  { This one passes characters on as they are: whatever the host's terminal
    understands is what the guest gets. Nearly all of them understand the VT100. }
  TTerminal = class
  protected
    FHost: THostConsole;
    { A character that has been cut to 7 bits }
    procedure Put(Value: longint); virtual;
  public
    constructor Create(AHost: THostConsole);
    function Read: longint; virtual;
    procedure Write(Value: longint); virtual;
    { Write can take a character without waiting. }
    function Ready: boolean; virtual;
  end;

  { --console raw: every 7-bit character, NUL and DEL included, for a terminal that does
    all of its own work. To a Tektronix 4010, DEL is half of a coordinate. }
  TRawTerminal = class(TTerminal)
  public
    procedure Write(Value: longint); override;
  end;

  { --line2: a terminal device other than standard input and output. Every 7-bit character
    passes. It never keeps the PDP-11 waiting: when the device can take no more, Ready is
    false, and the serial line stays busy. }
  TDeviceTerminal = class(TTerminal)
  private
    FHandle, FUnsent: longint;
  public
    constructor Create(const Path: string);
    function Read: longint; override;
    procedure Write(Value: longint); override;
    function Ready: boolean; override;
  end;

  { VT52 escape sequences, translated to those of the VT100. ESC < ends the
    translation. }
  TVt52 = class(TTerminal)
  private
    FState: (vtText, vtEscape, vtRow, vtColumn, vtAnsi);
    FRow: longint;
    procedure Send(const Text: string);
  protected
    procedure Put(Value: longint); override;
  end;

  { The LA36 DECwriter prints on paper, a line at a time, with 132 columns. }
  TLa36 = class(TTerminal)
  private
    FLine: string;
    FColumn: integer;
    procedure PrintLine;
  protected
    procedure Put(Value: longint); override;
  end;

implementation

uses BaseUnix, Unix, termio, EmuErrors;

const
  BEL = 7;
  BS  = 8;
  HT  = 9;
  LF  = 10;
  FF  = 12;
  CR  = 13;
  ESC = 27;
  DEL = 127;
  LINE_WIDTH = 132;

{ -- raw mode has to be undone however the program ends ------------------------------ }

var
  SavedMode: Termios;
  ModeSaved: boolean;
  Disconnected: boolean = false;       { the other end of the terminal has gone }

procedure RestoreMode;
begin
  if ModeSaved then
    TCSetAttr(0, TCSANOW, SavedMode);
  ModeSaved := false;
end;

procedure EndedBySignal(Signal: cint); cdecl;
begin
  RestoreMode;
  fpExit(128 + Signal);
end;

{ Only take note of it, so that the machine stops in the normal way and its snapshot is
  written. macOS sends this signal when a terminal closes, Linux mostly lets reads end. }
procedure NoteHangUp(Signal: cint); cdecl;
begin
  Disconnected := true;
end;

procedure SetRawMode;
var
  Mode: Termios;
begin
  if TCGetAttr(0, SavedMode) <> 0 then
    exit;
  ModeSaved := true;
  fpSignal(SIGTERM, @EndedBySignal);
  fpSignal(SIGHUP, @NoteHangUp);
  fpSignal(SIGINT, @EndedBySignal);
  Mode := SavedMode;
  CFMakeRaw(Mode);
  TCSetAttr(0, TCSANOW, Mode);
end;

{ -- THostConsole -------------------------------------------------------------------- }

constructor THostConsole.Create;
begin
  FIsTty := IsATTY(0) = 1;
  if FIsTty then
    SetRawMode;
end;

destructor THostConsole.Destroy;
begin
  Flush;
  RestoreMode;
  inherited;
end;

{ Take what has been typed. TimeoutMs < 0: wait for it. }
procedure THostConsole.Fill(TimeoutMs: integer);
var
  Ready: TFDSet;
  Buffer: array[0..255] of byte;
  Count, i: integer;
  Status: longint;
begin
  if Disconnected then
    FEof := true;
  if FEof or (FCount > high(FInput) - high(Buffer)) then
    exit;
  fpFD_ZERO(Ready);
  fpFD_SET(0, Ready);
  if TimeoutMs < 0 then
    Status := fpSelect(1, @Ready, nil, nil, ptimeval(nil))
  else
    Status := fpSelect(1, @Ready, nil, nil, TimeoutMs);
  if Status <= 0 then
    exit;
  Count := fpRead(0, Buffer, sizeof(Buffer));
  if Count <= 0 then
    FEof := not ((Count < 0) and (fpGetErrno = ESysEINTR));
  for i := 0 to Count - 1 do
    if Buffer[i] = KEY_BREAK then
    begin
      FBreak := true;                { not for the guest }
      FCount := 0;                   { and what it has not read is not for the monitor }
    end
    else if Buffer[i] <= 127 then         { the guest has no use for other characters }
    begin
      FInput[(FHead + FCount) mod length(FInput)] := Buffer[i];
      inc(FCount);
    end;
end;

function THostConsole.Read: longint;
begin
  if FCount = 0 then
    Fill(0);
  if FCount = 0 then
    exit(NO_BYTE);
  Result := FInput[FHead];
  FHead := (FHead + 1) mod length(FInput);
  dec(FCount);
end;

function THostConsole.ReadWait: longint;
begin
  Flush;
  while (FCount = 0) and not FEof do
    Fill(-1);
  FBreak := false;                   { the guest has stopped already }
  Result := Read;
end;

procedure THostConsole.Write(Value: longint);
begin
  FOutput[FOutputCount] := Value;
  inc(FOutputCount);
  if FOutputCount = length(FOutput) then
    Flush;
end;

procedure THostConsole.Flush;
var
  Done, Count: integer;
begin
  Done := 0;
  while Done < FOutputCount do
  begin
    Count := fpWrite(1, FOutput[Done], FOutputCount - Done);
    if Count > 0 then
      inc(Done, Count)
    else if fpGetErrno <> ESysEINTR then
      break;                         { nobody is reading: throw it away }
  end;
  FOutputCount := 0;
end;

procedure THostConsole.Sleep(Milliseconds: integer);
begin
  Flush;
  if FEof or (FCount > 0) then
    SysUtils.Sleep(Milliseconds)
  else
    Fill(Milliseconds);
end;

function THostConsole.HungUp: boolean;
begin
  Result := FIsTty and FEof;
end;

function THostConsole.BreakPressed: boolean;
begin
  Fill(0);
  Result := FBreak;
  FBreak := false;
end;

{ -- terminals ------------------------------------------------------------------------- }

constructor TTerminal.Create(AHost: THostConsole);
begin
  FHost := AHost;
end;

function TTerminal.Read: longint;
begin
  Result := FHost.Read;
end;

procedure TTerminal.Write(Value: longint);
begin
  Value := Value and 127;
  if (Value <> 0) and (Value <> DEL) then      { those only fill time }
    Put(Value);
end;

procedure TTerminal.Put(Value: longint);
begin
  FHost.Write(Value);
end;

function TTerminal.Ready: boolean;
begin
  Result := true;
end;

constructor TDeviceTerminal.Create(const Path: string);
begin
  inherited Create(nil);
  FUnsent := NO_BYTE;
  FHandle := fpOpen(Path, O_RDWR or O_NOCTTY or O_NONBLOCK);
  if FHandle < 0 then
    raise EUserError.CreateFmt('--line2: %s: %s', [Path, SysErrorMessage(fpGetErrno)]);
end;

function TDeviceTerminal.Read: longint;
var
  Value: byte;
begin
  Result := NO_BYTE;
  if fpRead(FHandle, Value, 1) = 1 then
    Result := Value and 127;
end;

procedure TDeviceTerminal.Write(Value: longint);
begin
  FUnsent := Value and 127;
  Ready;
end;

function TDeviceTerminal.Ready: boolean;
var
  Value: byte;
begin
  if FUnsent <> NO_BYTE then
  begin
    Value := FUnsent;
    { After any other error nobody is reading any more: throw it away. }
    if (fpWrite(FHandle, Value, 1) = 1)
      or ((fpGetErrno <> ESysEAGAIN) and (fpGetErrno <> ESysEINTR)) then
      FUnsent := NO_BYTE;
  end;
  Result := FUnsent = NO_BYTE;
end;

procedure TRawTerminal.Write(Value: longint);
begin
  Put(Value and 127);
end;

procedure TVt52.Send(const Text: string);
var
  c: char;
begin
  for c in Text do
    FHost.Write(ord(c));
end;

procedure TVt52.Put(Value: longint);
begin
  if (FState in [vtText, vtEscape]) and (Value = ESC) then
    FState := vtEscape
  else if (FState in [vtText, vtAnsi]) or ((FState = vtEscape) and (Value < 32)) then
    FHost.Write(Value)
  else if FState = vtRow then
  begin
    FRow := Value - 31;
    FState := vtColumn;
  end
  else if FState = vtColumn then
  begin
    Send(Format(#27'[%d;%dH', [FRow, Value - 31]));
    FState := vtText;
  end
  else
  begin
    FState := vtText;
    case chr(Value) of
      'A'..'D', 'H', 'J', 'K': Send(#27'[' + chr(Value));
      'I': Send(#27'M');                       { reverse line feed }
      'Y': FState := vtRow;                    { position: row and column follow }
      '<': FState := vtAnsi;
    end;
  end;
end;

procedure TLa36.PrintLine;
var
  c: char;
begin
  for c in TrimRight(FLine) do
    FHost.Write(ord(c));
  FHost.Write(CR);
  FHost.Write(LF);
  FLine := '';
  FColumn := 0;
end;

procedure TLa36.Put(Value: longint);
begin
  case Value of
    CR: FColumn := 0;
    LF: PrintLine;
    FF:
      begin
        PrintLine;
        FHost.Write(FF);
      end;
    BEL: FHost.Write(BEL);
    BS:
      if FColumn > 0 then
        dec(FColumn);
    HT:
      begin
        FColumn := (FColumn div 8 + 1) * 8;
        if FColumn >= LINE_WIDTH then
          FColumn := LINE_WIDTH - 1;
      end;
    32..126:
      if FColumn < LINE_WIDTH then
      begin
        while length(FLine) <= FColumn do
          FLine := FLine + ' ';
        inc(FColumn);
        FLine[FColumn] := chr(Value);          { over whatever is there }
      end;
  end;
end;

finalization
  RestoreMode;
end.
