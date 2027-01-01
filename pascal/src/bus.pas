{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ What is attached to the bus, and who gets it.

  TBusDevice is the contract that every device implements: a window of registers
  in the I/O page, interrupt requests, DMA, events and a state for snapshots. A
  device sees offsets into its own window, never bus addresses.

  TBackplane is the arbiter. The highest interrupt level wins, and among equals
  the device in the first slot. The Unibus (BR/BG, NPR) and the Q-Bus (BIRQ/BIAK,
  BDMG) work alike in this respect.

  Counterpart of pdp11/bus/ (abstract_bus.py, unibus.py, qbus.py). }
unit Bus;

{$mode objfpc}{$H+}{$modeswitch advancedrecords}

interface

uses SysUtils, SystemClock, StateIO;

const
  { Trap requests: one bit per trap, the most important one lowest }
  TRAP_RED   = 1 shl 0;       { kernel stack unusable }
  TRAP_ODD   = 1 shl 1;       { odd address }
  TRAP_MME   = 1 shl 2;       { memory management }
  TRAP_NXM   = 1 shl 3;       { nothing answered at the address }
  TRAP_PRV   = 1 shl 5;       { privileged instruction }
  TRAP_ILL   = 1 shl 6;       { reserved instruction }
  TRAP_BPT   = 1 shl 7;
  TRAP_IOT   = 1 shl 8;
  TRAP_EMT   = 1 shl 9;
  TRAP_TRAP  = 1 shl 10;
  TRAP_TRC   = 1 shl 11;      { trace (T bit) }
  TRAP_YEL   = 1 shl 12;      { kernel stack below its limit }
  TRAP_PWRFL = 1 shl 13;
  TRAP_FPE   = 1 shl 14;      { floating-point exception }

  { CPU error register (177766) }
  CPUERR_RED        = &004;
  CPUERR_YELLOW     = &010;
  CPUERR_IO_TIMEOUT = &020;   { nothing at an I/O page address }
  CPUERR_NXM        = &040;   { no memory at the address }
  CPUERR_ODD        = &100;
  CPUERR_HALT       = &200;   { HALT outside kernel mode }

type
  { Nothing answered an access, or it was not allowed. The CPU stops the
    instruction and takes the trap named by Request; 0 means none. }
  EBusAbort = class(Exception)
    Request: longint;
    CpuError: longint;
    constructor Create(ARequest, ACpuError: longint);
  end;

  { How a device reaches memory while it has the bus. Each access takes a bus
    cycle from the CPU, and raises EBusAbort when nothing answers. }
  TDmaHost = class
    function ReadWord(Address: longint): longint; virtual; abstract;
    procedure WriteWord(Address, Value: longint); virtual; abstract;
    function ReadByte(Address: longint): longint; virtual; abstract;
    procedure WriteByte(Address, Value: longint); virtual; abstract;
  end;

  { The interrupts that a device is asking for, the most important one first }
  TInterruptRequests = record
    Count: integer;
    Vector, Level: array[0..1] of longint;
    procedure Add(AVector, ALevel: longint);
  end;

  TBackplane = class;

  TBusDevice = class(TEventTarget)
  private
    FDmaRequest: boolean;
    { Vectors that the CPU has taken while the request stays up }
    FAcked: array[0..1] of longint;
    FAckedCount: integer;
    function IsAcked(Vector: longint): boolean;
    procedure ForgetDropped(const Requests: TInterruptRequests);
  protected
    FClock: TSystemClock;
    procedure SetDmaRequest(Value: boolean);
    { A new event has happened: interrupt again, even if the request has not
      dropped since the last one. }
    procedure Rearm(Vector: longint);
    procedure HandleEvent(Kind: TEventKind); virtual;
  public
    Name: string;
    WindowSize: longint;              { bytes }
    Base: longint;                    { address of the window }
    Backplane: TBackplane;            { nil for registers inside the CPU }
    Slot: integer;
    constructor Create(AClock: TSystemClock; const AName: string; ABase, AWindowSize: longint);

    { -- registers. Offsets are in bytes from the start of the window. }
    function ReadWord(Offset: longint): longint; virtual; abstract;
    procedure WriteWord(Offset, Value: longint); virtual; abstract;
    { Unless a device overrides them, a byte is read as half of its word, and
      written by reading the word, changing half of it and writing it back. }
    function ReadByte(Offset: longint): longint; virtual;
    procedure WriteByte(Offset, Value: longint); virtual;

    { -- interrupts }
    procedure GetRequests(var Requests: TInterruptRequests); virtual;
    { The CPU has taken the interrupt. The request stays quiet until its cause
      goes away and comes back, or the device calls Rearm. }
    procedure Acknowledge(Vector: longint); virtual;

    { -- DMA }
    property DmaRequest: boolean read FDmaRequest write SetDmaRequest;
    { The device has the bus: move one word (or byte). }
    procedure Tick; virtual;

    { The RESET instruction }
    procedure Reset; virtual;
    procedure ClearAcknowledged;
    procedure FireEvent(Kind: TEventKind); override; final;

    { -- snapshots }
    procedure State(Archive: TStateArchive); virtual;
    procedure AckState(Archive: TStateArchive);

    { -- the debugger }
    { Statistics for the "d" command }
    function Statistics: string; virtual;
    { Line for the "c" command: what is in the drive }
    function MediaDescription: string; virtual;
  end;

  TBackplane = class
  private
    FDevices: array of TBusDevice;
    FDmaMask: qword;                  { one bit per slot that wants the bus }
    FGranted: TBusDevice;
    function GetCount: integer;
    function GetDevice(Index: integer): TBusDevice;
  public
    { A device may have changed its interrupt requests: look again. }
    Changed: boolean;
    { The interrupt that is offered to the CPU. GrantLevel < 0: none. }
    GrantVector, GrantLevel: longint;
    constructor Create;
    { Plug a device into the next slot. }
    procedure Attach(Device: TBusDevice);
    procedure UpdateGrant;
    procedure AcknowledgeGrant;
    { The first device that wants to do DMA moves one word. }
    procedure ServiceDma;
    property DmaMask: qword read FDmaMask;
    property Count: integer read GetCount;
    property Devices[Index: integer]: TBusDevice read GetDevice; default;
  end;

implementation

constructor EBusAbort.Create(ARequest, ACpuError: longint);
begin
  inherited Create('bus timeout');
  Request := ARequest;
  CpuError := ACpuError;
end;

procedure TInterruptRequests.Add(AVector, ALevel: longint);
begin
  Vector[Count] := AVector;
  Level[Count] := ALevel;
  inc(Count);
end;

{ -- TBusDevice --------------------------------------------------------------- }

constructor TBusDevice.Create(AClock: TSystemClock; const AName: string;
  ABase, AWindowSize: longint);
begin
  FClock := AClock;
  Name := AName;
  Base := ABase;
  WindowSize := AWindowSize;
end;

function TBusDevice.ReadByte(Offset: longint): longint;
begin
  Result := ReadWord(Offset and not 1);
  if odd(Offset) then
    Result := Result shr 8
  else
    Result := Result and &377;
end;

procedure TBusDevice.WriteByte(Offset, Value: longint);
var
  Old: longint;
begin
  Old := ReadWord(Offset and not 1);
  if odd(Offset) then
    WriteWord(Offset and not 1, (Old and &377) or (Value shl 8))
  else
    WriteWord(Offset, (Old and &177400) or Value);
end;

procedure TBusDevice.GetRequests(var Requests: TInterruptRequests);
begin
end;

function TBusDevice.IsAcked(Vector: longint): boolean;
var
  i: integer;
begin
  for i := 0 to FAckedCount - 1 do
    if FAcked[i] = Vector then
      exit(true);
  Result := false;
end;

procedure TBusDevice.ForgetDropped(const Requests: TInterruptRequests);
var
  i, j, Kept: integer;
begin
  Kept := 0;
  for i := 0 to FAckedCount - 1 do
    for j := 0 to Requests.Count - 1 do
      if FAcked[i] = Requests.Vector[j] then
      begin
        FAcked[Kept] := FAcked[i];
        inc(Kept);
        break;
      end;
  FAckedCount := Kept;
end;

procedure TBusDevice.Acknowledge(Vector: longint);
begin
  if IsAcked(Vector) or (FAckedCount > high(FAcked)) then
    exit;
  FAcked[FAckedCount] := Vector;
  inc(FAckedCount);
end;

procedure TBusDevice.Rearm(Vector: longint);
var
  i: integer;
begin
  for i := 0 to FAckedCount - 1 do
    if FAcked[i] = Vector then
    begin
      dec(FAckedCount);
      FAcked[i] := FAcked[FAckedCount];
      exit;
    end;
end;

procedure TBusDevice.ClearAcknowledged;
begin
  FAckedCount := 0;
end;

procedure TBusDevice.SetDmaRequest(Value: boolean);
begin
  FDmaRequest := Value;
  if Backplane = nil then
    exit;
  if Value then
    Backplane.FDmaMask := Backplane.FDmaMask or (qword(1) shl Slot)
  else
    Backplane.FDmaMask := Backplane.FDmaMask and not (qword(1) shl Slot);
end;

procedure TBusDevice.Tick;
begin
end;

procedure TBusDevice.Reset;
begin
end;

procedure TBusDevice.HandleEvent(Kind: TEventKind);
begin
end;

procedure TBusDevice.FireEvent(Kind: TEventKind);
begin
  if Backplane <> nil then
    Backplane.Changed := true;
  HandleEvent(Kind);
end;

procedure TBusDevice.State(Archive: TStateArchive);
begin
end;

procedure TBusDevice.AckState(Archive: TStateArchive);
var
  List: specialize TArray<longint>;
  i, Swap: longint;
begin
  List := nil;
  SetLength(List, FAckedCount);
  for i := 0 to FAckedCount - 1 do
    List[i] := FAcked[i];
  if (FAckedCount = 2) and (List[0] > List[1]) then
  begin
    Swap := List[0];
    List[0] := List[1];
    List[1] := Swap;
  end;
  Archive.IntList('int_acked', List);
  if Archive.Saving then
    exit;
  FAckedCount := 0;
  for i := 0 to high(List) do
    if FAckedCount <= high(FAcked) then
    begin
      FAcked[FAckedCount] := List[i];
      inc(FAckedCount);
    end;
end;

function TBusDevice.Statistics: string;
begin
  Result := '';
end;

function TBusDevice.MediaDescription: string;
begin
  Result := '';
end;

{ -- TBackplane --------------------------------------------------------------- }

constructor TBackplane.Create;
begin
  Changed := true;
  GrantLevel := -1;
end;

function TBackplane.GetCount: integer;
begin
  Result := length(FDevices);
end;

function TBackplane.GetDevice(Index: integer): TBusDevice;
begin
  Result := FDevices[Index];
end;

procedure TBackplane.Attach(Device: TBusDevice);
begin
  Device.Slot := length(FDevices);
  Device.Backplane := self;
  SetLength(FDevices, length(FDevices) + 1);
  FDevices[high(FDevices)] := Device;
  Device.SetDmaRequest(Device.DmaRequest);
  Changed := true;
end;

procedure TBackplane.UpdateGrant;
var
  Requests: TInterruptRequests;
  Device: TBusDevice;
  i, j: integer;
begin
  Changed := false;
  GrantLevel := -1;
  for i := 0 to high(FDevices) do
  begin
    Device := FDevices[i];
    Requests.Count := 0;
    Device.GetRequests(Requests);
    if Device.FAckedCount > 0 then
      Device.ForgetDropped(Requests);
    for j := 0 to Requests.Count - 1 do
      if (Requests.Level[j] > GrantLevel) and not Device.IsAcked(Requests.Vector[j]) then
      begin
        GrantLevel := Requests.Level[j];
        GrantVector := Requests.Vector[j];
        FGranted := Device;
      end;
  end;
end;

procedure TBackplane.AcknowledgeGrant;
begin
  FGranted.Acknowledge(GrantVector);
  Changed := true;
end;

procedure TBackplane.ServiceDma;
begin
  Changed := true;
  FDevices[BsfQWord(FDmaMask)].Tick;
end;

end.
