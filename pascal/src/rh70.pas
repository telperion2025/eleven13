{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ The RH70 Massbus controller of the 11/70, as far as it is the same for disks (unit
  Rh70Disk, at 176700) and tapes (unit Rh70Tape, at 172440).

  The controller has these registers; all others are in the drive that RHCS2 selects:

    +0  RHCS1  <15> special condition, <14> transfer error, <9:8> address bits
               17-16, <7> ready, <6> interrupt enable, <5:1> function, <0> go.
               The function is in the drive.
    +2  RHWC   word count, two's complement
    +4  RHBA   memory address <15:0>
    +10 RHCS2  errors, <5> clear, <3> do not increment the address, <2:0> unit
    +16        attention summary: one bit for each drive
    +22 RHDB   data buffer
        RHBAE  memory address <21:16>
        RHCS3

  It carries out one data transfer at a time and moves one word per bus cycle, straight
  to 22-bit physical memory. It interrupts when a transfer ends, when interrupt enable
  and ready are written together, and while a drive asks for attention.

  Counterpart of pdp11/devices/rh70.py. The bits are those of bus/massbus.py. }
unit Rh70;

{$mode objfpc}{$H+}

interface

uses SysUtils, SystemClock, Bus, StateIO;

const
  { Registers of the controller that are in the same place for disks and tapes }
  RH_CS1       = &00;
  RH_WC        = &02;
  RH_BA        = &04;
  RH_CS2       = &10;
  RH_ATTENTION = &16;
  RH_DB        = &22;

  CS1_GO       = &000001;
  CS1_FUNCTION = &000076;
  CS1_IE       = &000100;
  CS1_READY    = &000200;
  CS1_ADDRESS  = &001400;
  CS1_DRIVE    = &004000;         { drive available }
  CS1_ERROR    = &040000;
  CS1_SPECIAL  = &100000;

  CS2_UNIT     = &000007;

  { Drive status bits that disks and tapes have in common }
  DS_ONLINE    = &010000;
  DS_MOVING    = &020000;
  DS_ERROR     = &040000;
  DS_ATTENTION = &100000;

  FN_FIRST_TRANSFER = &24;        { this and higher functions transfer data }

type
  { What a transfer does with each word. The order is that of the snapshots. }
  TDirection = (dirToMemory, dirFromMemory, dirCompare);

  TMassbusController = class(TBusDevice)
  private
    FDma: TDmaHost;
    FVector: longint;
    FBaeOffset: longint;                { RHBAE; RHCS3 is the next register }
    FIe, FReady, FTransferError: boolean;
    FCs3, FDb: longint;
    FBa: longint;                       { all 22 bits }
    FInterrupt: boolean;                { a transfer ended, or software asked for one }
    FDirection: TDirection;
    procedure Clear;
    function UnitSelected: boolean;
    function SpecialCondition: boolean;
    function ReadCs1: longint;
    procedure WriteCs1(Value: longint; Low, High: boolean);
    procedure WriteRegister(Reg, Value: longint; Low, High: boolean);
    procedure ClearErrors;
  protected
    FCs2, FWc: longint;
    FBuffer: TBytes;
    FPosition: longint;                 { words done in the buffer }

    { -- what the drives do }
    procedure ResetDrives; virtual; abstract;
    { Does a drive answer to this unit number? }
    function UnitExists(Number: longint): boolean; virtual; abstract;
    { One bit for each drive that asks for attention }
    function AttentionSummary: longint; virtual; abstract;
    procedure ClearAttention(Mask: longint); virtual; abstract;
    { The bits of RHCS1 that are in the selected drive: last function, go }
    function DriveCs1: longint; virtual; abstract;
    function ReadDrive(Reg: longint): longint; virtual; abstract;
    procedure WriteDrive(Reg, Value: longint); virtual; abstract;
    { Give the selected drive a command. True: it has started. }
    function Command(Func: longint; Go: boolean): boolean; virtual; abstract;
    { All words of the buffer have moved, or Stop: the transfer must end. }
    procedure BufferDone(Stop: boolean); virtual; abstract;

    { Start moving the words of a buffer. }
    procedure Move(const Buffer: TBytes; Direction: TDirection);
    { End the transfer. DriveError: the drive had a problem with it. }
    procedure Finish(DriveError: boolean); virtual;
  public
    constructor Create(AClock: TSystemClock; ADma: TDmaHost; const AName: string;
      ABase, AWindowSize, AVector, ABaeOffset: longint);
    procedure Reset; override;
    function ReadWord(Offset: longint): longint; override;
    procedure WriteWord(Offset, Value: longint); override;
    procedure WriteByte(Offset, Value: longint); override;
    procedure Tick; override;
    procedure GetRequests(var Requests: TInterruptRequests); override;
    procedure Acknowledge(Vector: longint); override;
    procedure State(Archive: TStateArchive); override;
  end;

implementation

const
  CS2_NO_INCREMENT = &000010;
  CS2_CLEAR        = &000040;
  CS2_IN_READY     = &000100;
  CS2_OUT_READY    = &000200;
  CS2_PROGRAM      = &002000;     { transfer command while one is running }
  CS2_NO_MEMORY    = &004000;
  CS2_NO_DRIVE     = &010000;
  CS2_WRITE_CHECK  = &040000;
  CS2_RW           = &021037;
  CS2_ERRORS       = &177400;

  CS3_WRITE_CHECK  = &004000;
  CS3_ERRORS       = &174000;
  CS3_RW           = &17;

  LEVEL = 5;

constructor TMassbusController.Create(AClock: TSystemClock; ADma: TDmaHost;
  const AName: string; ABase, AWindowSize, AVector, ABaeOffset: longint);
begin
  inherited Create(AClock, AName, ABase, AWindowSize);
  FDma := ADma;
  FVector := AVector;
  FBaeOffset := ABaeOffset;
  Clear;
  ResetDrives;
end;

procedure TMassbusController.Clear;
begin
  FIe := false;
  FReady := true;
  FTransferError := false;
  FWc := 0;
  FBa := 0;
  FCs2 := 0;
  FCs3 := 0;
  FDb := 0;
  FInterrupt := false;
  DmaRequest := false;
  FDirection := dirToMemory;
  FBuffer := nil;
  FPosition := 0;
end;

procedure TMassbusController.Reset;
begin
  FClock.CancelOwnedBy(self);
  Clear;
  ResetDrives;
end;

{ -- registers ----------------------------------------------------------------------- }

{ Selecting a drive that is not there is an error. }
function TMassbusController.UnitSelected: boolean;
begin
  Result := UnitExists(FCs2 and CS2_UNIT);
  if not Result then
    FCs2 := FCs2 or CS2_NO_DRIVE;
end;

function TMassbusController.SpecialCondition: boolean;
begin
  Result := FTransferError or (FCs2 and CS2_ERRORS <> 0) or (AttentionSummary <> 0);
end;

function TMassbusController.ReadCs1: longint;
var
  Present: boolean;
begin
  Present := UnitSelected;
  Result := FBa shr 8 and CS1_ADDRESS;
  if Present then
    Result := Result or DriveCs1 or CS1_DRIVE;
  if FIe then
    Result := Result or CS1_IE;
  if FReady then
    Result := Result or CS1_READY;
  if FTransferError or (FCs2 and CS2_ERRORS <> 0) then
    Result := Result or CS1_ERROR;
  if SpecialCondition then
    Result := Result or CS1_SPECIAL;
end;

function TMassbusController.ReadWord(Offset: longint): longint;
begin
  case Offset of
    RH_CS1: Result := ReadCs1;
    RH_WC: Result := FWc;
    RH_BA: Result := FBa and &177777;
    RH_CS2: Result := FCs2 or CS2_IN_READY or CS2_OUT_READY;
    RH_DB: Result := FDb;
  else
    if Offset = FBaeOffset then
      Result := FBa shr 16
    else if Offset = FBaeOffset + 2 then
    begin
      Result := FCs3;
      if FIe then
        Result := Result or CS1_IE;
    end
    else if not UnitSelected then
    begin
      Result := 0;
      if Offset = RH_ATTENTION then
        Result := AttentionSummary;
    end
    else if Offset = RH_ATTENTION then
      Result := AttentionSummary
    else
      Result := ReadDrive(Offset);
  end;
end;

procedure TMassbusController.WriteWord(Offset, Value: longint);
begin
  WriteRegister(Offset, Value, true, true);
end;

procedure TMassbusController.WriteByte(Offset, Value: longint);
begin
  if odd(Offset) then
    WriteRegister(Offset - 1, Value shl 8, false, true)
  else
    WriteRegister(Offset, Value, true, false);
end;

{ Write a register, or only its low or high byte. Then the rest of Value is 0. }
procedure TMassbusController.WriteRegister(Reg, Value: longint; Low, High: boolean);

  function Merge(Old: longint): longint;
  begin
    Result := Old;
    if Low then
      Result := (Result and not &377) or (Value and &377);
    if High then
      Result := (Result and not &177400) or (Value and &177400);
  end;

begin
  case Reg of
    RH_CS1: WriteCs1(Value, Low, High);
    RH_WC: FWc := Merge(FWc);
    RH_BA: FBa := Merge(FBa) and not 1;
    RH_CS2:
      if Value and CS2_CLEAR <> 0 then
        Reset
      else
        FCs2 := (FCs2 and not CS2_RW) or (Merge(FCs2) and CS2_RW);
    RH_DB: FDb := Merge(FDb);
    RH_ATTENTION: ClearAttention(Value);
  else
    if Reg = FBaeOffset then
    begin
      if Low then
        FBa := (FBa and &177777) or (Value and &77) shl 16;
    end
    else if Reg = FBaeOffset + 2 then
    begin
      if Low then
      begin
        FCs3 := (FCs3 and not CS3_RW) or (Value and CS3_RW);
        FIe := Value and CS1_IE <> 0;
      end;
    end
    else if UnitSelected then
      WriteDrive(Reg, Value);               { drives do not see that it is a byte }
  end;
end;

procedure TMassbusController.WriteCs1(Value: longint; Low, High: boolean);
var
  Func: longint;
  Go, IsTransfer: boolean;
begin
  if Value and CS1_ERROR <> 0 then
    ClearErrors;
  if High and FReady then
    FBa := (FBa and not (3 shl 16)) or (Value and CS1_ADDRESS) shl 8;
  if not Low then
    exit;
  if Value and (CS1_READY or CS1_IE) = CS1_READY or CS1_IE then
    FInterrupt := true;
  FIe := Value and CS1_IE <> 0;
  Func := (Value and CS1_FUNCTION) shr 1;
  Go := Value and CS1_GO <> 0;
  IsTransfer := Go and (Func >= FN_FIRST_TRANSFER);
  if IsTransfer and not FReady then
    FCs2 := FCs2 or CS2_PROGRAM
  else if UnitSelected and Command(Func, Go) and IsTransfer then
  begin
    ClearErrors;
    FReady := false;
  end;
end;

procedure TMassbusController.ClearErrors;
begin
  FTransferError := false;
  FCs2 := FCs2 and not CS2_ERRORS;
  FCs3 := FCs3 and not CS3_ERRORS;
end;

{ -- data transfer ---------------------------------------------------------------------- }

procedure TMassbusController.Move(const Buffer: TBytes; Direction: TDirection);
begin
  FBuffer := Buffer;
  FDirection := Direction;
  FPosition := 0;
  DmaRequest := true;
end;

procedure TMassbusController.Tick;
var
  Stop: boolean;
begin
  try
    if FDirection = dirToMemory then
      FDma.WriteWord(FBa, PWord(FBuffer)[FPosition])
    else
    begin
      FDb := FDma.ReadWord(FBa);
      if FDirection = dirFromMemory then
        PWord(FBuffer)[FPosition] := FDb
      else if FDb <> PWord(FBuffer)[FPosition] then
      begin
        FCs2 := FCs2 or CS2_WRITE_CHECK;
        FCs3 := FCs3 or CS3_WRITE_CHECK;
      end;
    end;
  except
    on EBusAbort do
    begin
      FCs2 := FCs2 or CS2_NO_MEMORY;
      Finish(false);
      exit;
    end;
  end;
  if FCs2 and CS2_NO_INCREMENT = 0 then
    FBa := (FBa + 2) and &17777777;
  FWc := (FWc + 1) and &177777;
  inc(FPosition);
  Stop := (FWc = 0) or (FCs2 and CS2_WRITE_CHECK <> 0);
  if Stop or (2 * FPosition >= length(FBuffer)) then
    BufferDone(Stop);
end;

procedure TMassbusController.Finish(DriveError: boolean);
begin
  DmaRequest := false;
  FTransferError := DriveError or (FCs2 and CS2_ERRORS <> 0);
  FReady := true;
  FInterrupt := FIe;
end;

{ -- interrupts --------------------------------------------------------------------------- }

procedure TMassbusController.GetRequests(var Requests: TInterruptRequests);
begin
  if FInterrupt or (FIe and FReady and SpecialCondition) then
    Requests.Add(FVector, LEVEL);
end;

{ Clearing interrupt enable drops the request, so that the next one is always new. }
procedure TMassbusController.Acknowledge(Vector: longint);
begin
  FIe := false;
  FInterrupt := false;
end;

procedure TMassbusController.State(Archive: TStateArchive);
var
  Active: boolean;
  Direction: longint;
begin
  Archive.Int('base', Base);
  Archive.Bool('ie', FIe);
  Archive.Bool('done', FReady);
  Archive.Bool('transfer_error', FTransferError);
  Archive.Int('wc', FWc);
  Archive.Int('ba', FBa);
  Archive.Int('cs2', FCs2);
  Archive.Int('cs3', FCs3);
  Archive.Int('db', FDb);
  Archive.Bool('interrupt', FInterrupt);
  Active := DmaRequest;
  Archive.Bool('active', Active);
  DmaRequest := Active;
  Direction := ord(FDirection);
  Archive.Int('direction', Direction);
  FDirection := TDirection(Direction mod 3);
  Archive.Int('position', FPosition);
  Archive.Hex('buffer', FBuffer);
end;

end.
