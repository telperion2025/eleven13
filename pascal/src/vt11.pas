{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ VT11 graphic display processor, at 176600.

    176600 DPC  address of the display program; writing it starts the processor
    176602 MPR  mode and intensity
    176604 XPR  graphplot increment and x position
    176606 YPR  character and y position

  It fetches one word of its display program per bus cycle and draws into a frame
  buffer. Nothing shows the picture: only snapshots contain it. Characters are not
  drawn, and there is no light pen.

  Counterpart of pdp11/graphics/framebuffer.py. }
unit Vt11;

{$mode objfpc}{$H+}

interface

uses SysUtils, SystemClock, Bus, StateIO;

const
  VT11_BASE = &176600;

type
  TVt11 = class(TBusDevice)
  private
    FDma: TDmaHost;
    FDpc, FMode, FIntensity: longint;
    FLightPenIe, FLightPen, FStopped, FLightPenHit: boolean;
    FX, FY: longint;                  { of the beam: 12 bits }
    FCharacter, FStep: longint;
    FFirst: longint;                  { first word of a two-word instruction, or -1 }
    FInterrupt: boolean;
    FFetches: longint;
    FPixels: TBytes;                  { one bit each }
    procedure SetPixel(X, Y: longint);
    procedure DrawTo(X, Y: longint);
    procedure Control(Value: longint);
    procedure Data(Value: longint);
  public
    constructor Create(AClock: TSystemClock; ADma: TDmaHost);
    procedure Reset; override;
    function ReadWord(Offset: longint): longint; override;
    procedure WriteWord(Offset, Value: longint); override;
    procedure Tick; override;
    procedure GetRequests(var Requests: TInterruptRequests); override;
    procedure Acknowledge(Vector: longint); override;
    procedure State(Archive: TStateArchive); override;
  end;

implementation

const
  DPC = 0;
  MPR = 2;
  XPR = 4;
  YPR = 6;

  WIDTH = 1024;
  POSITION_MASK = &7777;
  CHARACTER_WIDTH = 14;

  MODE_CHARACTER    = 0;
  MODE_SHORT_VECTOR = 1;
  MODE_LONG_VECTOR  = 2;
  MODE_POINT        = 3;
  MODE_GRAPH_X      = 4;
  MODE_GRAPH_Y      = 5;
  MODE_RELATIVE     = 6;

  DISPLAY_STOP = &173400;
  DISPLAY_NOP  = &164000;

  VECTOR = &320;
  LEVEL  = 4;

constructor TVt11.Create(AClock: TSystemClock; ADma: TDmaHost);
begin
  inherited Create(AClock, 'VT11', VT11_BASE, &40);
  FDma := ADma;
  SetLength(FPixels, WIDTH * WIDTH div 8);
  Reset;
end;

procedure TVt11.Reset;
begin
  FDpc := 0;
  FMode := MODE_CHARACTER;
  FIntensity := 4;
  FLightPenIe := false;
  FLightPen := false;
  FStopped := false;
  FLightPenHit := false;
  FX := 0;
  FY := 0;
  FCharacter := 0;
  FStep := 0;
  DmaRequest := false;
  FFirst := -1;
  FInterrupt := false;
  FFetches := 0;
end;

function TVt11.ReadWord(Offset: longint): longint;
begin
  case Offset of
    DPC: Result := FDpc;
    MPR:
      begin
        Result := FMode shl 11 or FIntensity shl 8;
        if FStopped then
          Result := Result or &100000;
        if FLightPenHit then
          Result := Result or &200;
      end;
    XPR: Result := FStep shl 10 or FX shr 2;
    YPR: Result := FCharacter shl 10 or FY shr 2;
  else                                         { only the VS60 has more }
    raise EBusAbort.Create(TRAP_NXM, CPUERR_IO_TIMEOUT);
  end;
end;

procedure TVt11.WriteWord(Offset, Value: longint);
begin
  case Offset of
    DPC:
      begin
        FDpc := Value and &177776;
        FStopped := false;
        FInterrupt := false;
        DmaRequest := true;
        FFirst := -1;
      end;
    MPR:
      begin
        FMode := Value shr 11 and 15;
        if Value and &400 <> 0 then
          FIntensity := Value shr 7 and 7;
        FLightPenIe := Value and &100 <> 0;
        FLightPen := Value and &40 <> 0;
      end;
    XPR:
      begin
        FStep := Value shr 10;
        FX := (Value and &1777) shl 2;
      end;
    YPR:
      begin
        FCharacter := Value shr 10;
        FY := (Value and &1777) shl 2;
      end;
  else
    raise EBusAbort.Create(TRAP_NXM, CPUERR_IO_TIMEOUT);
  end;
end;

procedure TVt11.Tick;
var
  Value: longint;
begin
  try
    Value := FDma.ReadWord(FDpc);
  except
    on EBusAbort do
      Value := DISPLAY_STOP;
  end;
  inc(FFetches);
  FDpc := (FDpc + 2) and &177777;
  if Value and &100000 <> 0 then
    Control(Value)
  else
    Data(Value);
end;

procedure TVt11.Control(Value: longint);
var
  Code: longint;
begin
  FFirst := -1;
  Code := Value shr 11 and 15;
  if Code <= 7 then                            { set the graphic mode }
  begin
    FMode := Code;
    if Value and &400 <> 0 then
      FIntensity := Value shr 7 and 7;
    FLightPenIe := Value and &100 <> 0;
    FLightPen := Value and &40 <> 0;
  end
  else if Value = DISPLAY_STOP then
  begin
    DmaRequest := false;
    FStopped := true;
    FInterrupt := true;
  end
  else if (Code = 8) and (Value <> DISPLAY_NOP) then
    FDpc := (Value and &1777) shl 1;           { jump }
end;

function SignExtend(Value, Bits: longint): longint;
begin
  Result := Value and (1 shl Bits - 1);
  if Result shr (Bits - 1) <> 0 then
    dec(Result, 1 shl Bits);
end;

{ A word in the current graphic mode }
procedure TVt11.Data(Value: longint);
var
  First, Dx, Dy: longint;
begin
  case FMode of
    MODE_CHARACTER:
      begin
        FCharacter := Value and &77;
        FX := (FX + CHARACTER_WIDTH) and POSITION_MASK;
      end;
    MODE_SHORT_VECTOR:
      begin
        Dx := SignExtend(Value, 5) shl 2;
        Dy := SignExtend(Value shr 5, 4) shl 2;
        if Value and &1000 <> 0 then
          DrawTo(FX + Dx, FY + Dy)
        else
        begin
          FX := (FX + Dx) and POSITION_MASK;
          FY := (FY + Dy) and POSITION_MASK;
        end;
      end;
    MODE_LONG_VECTOR, MODE_POINT, MODE_RELATIVE:
      begin
        if FFirst < 0 then
        begin
          FFirst := Value;
          exit;
        end;
        First := FFirst;
        FFirst := -1;
        if FMode = MODE_POINT then
        begin
          FX := (First and &1777) shl 2;
          FY := (Value and &1777) shl 2;
          SetPixel(FX, FY);
          exit;
        end;
        Dx := SignExtend(First, 10) shl 2;
        Dy := SignExtend(Value, 10) shl 2;
        if FMode = MODE_LONG_VECTOR then
          DrawTo(FX + Dx, FY + Dy)
        else
        begin
          FX := (FX + Dx) and POSITION_MASK;
          FY := (FY + Dy) and POSITION_MASK;
          SetPixel(FX, FY);
        end;
      end;
    MODE_GRAPH_X, MODE_GRAPH_Y:
      begin
        FStep := Value shr 10;
        if FMode = MODE_GRAPH_X then
          FX := (Value and &1777) shl 2
        else
          FY := (Value and &1777) shl 2;
        SetPixel(FX, FY);
      end;
  end;
end;

procedure TVt11.SetPixel(X, Y: longint);
begin
  if (X < WIDTH) and (Y < WIDTH) then
    FPixels[(Y * WIDTH + X) shr 3] := FPixels[(Y * WIDTH + X) shr 3] or 1 shl (X and 7);
end;

{ Bresenham's algorithm, both ends included }
procedure TVt11.DrawTo(X, Y: longint);
var
  Dx, Dy, StepX, StepY, Error, Twice: longint;
begin
  X := X and POSITION_MASK;
  Y := Y and POSITION_MASK;
  Dx := abs(X - FX);
  Dy := -abs(Y - FY);
  StepX := 1;
  if FX >= X then
    StepX := -1;
  StepY := 1;
  if FY >= Y then
    StepY := -1;
  Error := Dx + Dy;
  while true do
  begin
    SetPixel(FX, FY);
    if (FX = X) and (FY = Y) then
      exit;
    Twice := 2 * Error;
    if Twice >= Dy then
    begin
      inc(Error, Dy);
      inc(FX, StepX);
    end;
    if Twice <= Dx then
    begin
      inc(Error, Dx);
      inc(FY, StepY);
    end;
  end;
end;

procedure TVt11.GetRequests(var Requests: TInterruptRequests);
begin
  if FInterrupt then
    Requests.Add(VECTOR, LEVEL);
end;

procedure TVt11.Acknowledge(Vector: longint);
begin
  FInterrupt := false;
end;

procedure TVt11.State(Archive: TStateArchive);
var
  Running: boolean;
  Pending: specialize TArray<longint>;
  WordNumber: longint;
begin
  Archive.Int('base', Base);
  Archive.Remark('crt', 'VR17');
  Archive.Int('dpc', FDpc);
  Archive.Int('mode', FMode);
  Archive.Int('intensity', FIntensity);
  Archive.Bool('lp_int', FLightPenIe);
  Archive.Bool('lp_ena', FLightPen);
  Archive.Bool('internal_stop', FStopped);
  Archive.Bool('lp_hit', FLightPenHit);
  Archive.Int('x', FX);
  Archive.Int('y', FY);
  Archive.Int('char_buf', FCharacter);
  Archive.Int('gstep', FStep);
  Running := DmaRequest;
  Archive.Bool('running', Running);
  DmaRequest := Running;
  WordNumber := -1;
  Archive.Int('word_no', WordNumber);
  Pending := nil;
  if FFirst >= 0 then
    Insert(FFirst, Pending, 0);
  Archive.IntList('pending', Pending);
  FFirst := -1;
  if Pending <> nil then
    FFirst := Pending[0];
  Archive.Bool('int_pending', FInterrupt);
  Archive.Int('fetches', FFetches);
  Archive.Hex('fb', FPixels);
  if length(FPixels) <> WIDTH * WIDTH div 8 then
    SetLength(FPixels, WIDTH * WIDTH div 8);
end;

end.
