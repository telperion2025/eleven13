{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ The system board: memory, the I/O page and everything that decides where an
  address goes.

  The CPU's addresses are physical on the 11/03 and 11/20. On the 11/70 and 11/94
  they are virtual, and go through memory management (unit Mmu) to a 22-bit
  physical address. The I/O page is the top 8 KB of the physical address space.
  Devices on the Unibus or Q-Bus reach memory through DmaPort, which applies the
  Unibus map or the Q22 map; the Massbus controllers have MassbusPort, with
  22-bit physical addresses. Every transfer counts one bus cycle in CyclesUsed.

  When nothing answers, or a word is at an odd address, EBusAbort is raised. The
  LSI-11 ignores address bit 0 instead.

  Counterpart of pdp11/board.py, pdp11/memory/ and pdp11/cpu/control_registers.py. }
unit Board;

{$mode objfpc}{$H+}

interface

uses SysUtils, Profiles, SystemClock, Bus, CpuState, Mmu, StateIO;

const
  IOPAGE_BASE = &160000;          { devices are named by their 16-bit addresses }
  IOPAGE_SIZE = &20000;
  { 173000-173777. A 512-word PROM image reaches 174777, where the RL11 lives:
    past this window an attached device wins. }
  ROM_WINDOW = &1000;

type
  TWordArray = array of word;

  { The bus map registers: what a DMA address means }
  TBusMap = class(TBusDevice)
  protected
    FEntries: array of longint;
    function EntryCount: longint; inline;
  public
    function Translate(Address: longint): longint; virtual; abstract;
    function ReadWord(Offset: longint): longint; override;
    procedure State(Archive: TStateArchive); override;
  end;

  { 11/70: 31 entries that map 8 KB pages of the 18-bit Unibus. Page 31 is the
    I/O page. MMR3 <5> turns the map on. }
  TUnibusMap = class(TBusMap)
  public
    constructor Create;
    function Translate(Address: longint): longint; override;
    procedure WriteWord(Offset, Value: longint); override;
  end;

  { 11/94: 16 entries that map 256 KB blocks of the 22-bit Q-Bus. Always on. }
  TQ22Map = class(TBusMap)
  public
    constructor Create;
    function Translate(Address: longint): longint; override;
    procedure WriteWord(Offset, Value: longint); override;
  end;

  { The PSW at 177776. Only the 11/20 lets a write here change the T bit. }
  TPswWindow = class(TBusDevice)
  private
    FState: TCpuState;
    FSetsT: boolean;
  public
    constructor Create(AState: TCpuState; SetsT: boolean);
    function ReadWord(Offset: longint): longint; override;
    procedure WriteWord(Offset, Value: longint); override;
    procedure State(Archive: TStateArchive); override;
  end;

  { The register block at 177740: cache, memory size, CPU error, program interrupt
    requests, stack limit. There is no cache, so its registers only remember what
    was written to them. }
  TCpuRegisters = class(TBusDevice)
  private
    FState: TCpuState;
    FMemoryBlocks: longint;
    FIsJ11: boolean;
    FCacheControl, FMicroBreak: longint;
    procedure Check(Reg: longint);
  public
    constructor Create(AState: TCpuState; MemoryBytes: longint; IsJ11: boolean);
    function ReadWord(Offset: longint): longint; override;
    procedure WriteWord(Offset, Value: longint); override;
    procedure WriteByte(Offset, Value: longint); override;
    procedure Reset; override;
    procedure State(Archive: TStateArchive); override;
  end;

  { Console switches (read) and lights (write), at 177570 }
  TSwitchRegister = class(TBusDevice)
  public
    Switches, Display: longint;
    constructor Create;
    function ReadWord(Offset: longint): longint; override;
    procedure WriteWord(Offset, Value: longint); override;
    procedure WriteByte(Offset, Value: longint); override;
    procedure State(Archive: TStateArchive); override;
  end;

  TSystemBoard = class
  private
    FAddressMask: longint;
    FIoBase: longint;                    { physical address of the I/O page }
    FRamLimit: longint;                  { RAM that the I/O page does not hide, in bytes }
    FTolerant: boolean;                  { address bit 0 is ignored }
    FModifyPa: longint;                  { where ReadModify read, or -1: not in RAM }
    FOwner: array[0..IOPAGE_SIZE - 1] of TBusDevice;
    FWindows: array of TBusDevice;
    function OddAddress(Va: longint): longint;
    procedure NoMemory(IsWord: boolean; Pa: longint);
    function Resolve(IoAddress: longint): TBusDevice; inline;
    function RomOffset(IoAddress: longint): longint;
    function SlowReadWord(Pa: longint): longint;
    procedure SlowWriteWord(Pa, Value: longint);
    function SlowReadByte(Pa: longint): longint;
    procedure SlowWriteByte(Pa, Value: longint);
    function MapVa(Va, Mode: longint; ISpace, IsWrite: boolean): longint; inline;
    function GetWindowCount: integer;
    function GetWindow(Index: integer): TBusDevice;
  public
    Profile: TMachineProfile;
    Clock: TSystemClock;
    State: TCpuState;
    Mmu: TMmu;                           { nil on the 11/03 and 11/20 }
    BusMap: TBusMap;                     { likewise }
    CpuRegisters: TCpuRegisters;         { likewise }
    SwitchRegister: TSwitchRegister;     { nil on the 11/03 and 11/94 }
    Backplane: TBackplane;
    DmaPort, MassbusPort: TDmaHost;
    Ram: TWordArray;
    Rom: TWordArray;                     { empty: no boot PROM }
    RomBase: longint;
    CyclesUsed: longint;                 { bus transfers in this instruction }

    { RamWords = 0: as much as the machine can have }
    constructor Create(const AProfile: TMachineProfile; AClock: TSystemClock;
      RamWords: longint = 0);
    destructor Destroy; override;

    { -- physical addresses }
    function PhysicalReadWord(Pa: longint): longint; inline;
    procedure PhysicalWriteWord(Pa, Value: longint); inline;
    function PhysicalReadByte(Pa: longint): longint; inline;
    procedure PhysicalWriteByte(Pa, Value: longint); inline;

    { -- the CPU's addresses, in the current mode. ISpace selects instruction
      space on machines that separate it from data. }
    function ReadWord(Va: longint; ISpace: boolean = false): longint;
    procedure WriteWord(Va, Value: longint; ISpace: boolean = false);
    function ReadByte(Va: longint; ISpace: boolean = false): longint;
    procedure WriteByte(Va, Value: longint; ISpace: boolean = false);
    { The next word of the instruction stream }
    function FetchWord(Va: longint): longint; inline;
    { Read an operand that the instruction then writes with WriteModified:
      write access is checked before the read. }
    function ReadModifyWord(Va: longint; ISpace: boolean): longint;
    function ReadModifyByte(Va: longint; ISpace: boolean): longint;
    procedure WriteModifiedWord(Va, Value: longint; ISpace: boolean);
    procedure WriteModifiedByte(Va, Value: longint; ISpace: boolean);
    { In a given mode }
    function ReadWordMode(Va, Mode: longint; ISpace: boolean): longint;
    procedure WriteWordMode(Va, Value, Mode: longint; ISpace: boolean);

    { Read a word as the CPU would see it, for the console and the debugger: the
      program's memory management registers and flags stay as they were. }
    function ExamineWord(Va: longint; ISpace: boolean = false): longint;

    { -- the I/O page }
    procedure AttachWindow(Device: TBusDevice);
    { Attach a device's registers and plug it into the next backplane slot. }
    procedure AttachDevice(Device: TBusDevice);
    function IsAssigned(IoAddress: longint): boolean;
    procedure ResetCpuRegisters;
    property WindowCount: integer read GetWindowCount;
    property Windows[Index: integer]: TBusDevice read GetWindow;
  end;

implementation

uses EmuErrors;

type
  TDmaPort = class(TDmaHost)
  private
    FBoard: TSystemBoard;
    FUseMap: boolean;
    function Physical(Address: longint): longint;
  public
    constructor Create(ABoard: TSystemBoard; UseMap: boolean);
    function ReadWord(Address: longint): longint; override;
    procedure WriteWord(Address, Value: longint); override;
    function ReadByte(Address: longint): longint; override;
    procedure WriteByte(Address, Value: longint); override;
  end;

const
  { Offsets from 177740 }
  REG_MEMORY_ERROR  = &04;
  REG_CACHE_CONTROL = &06;
  REG_MAINTENANCE   = &10;
  REG_HIT_MISS      = &12;
  REG_LOWER_SIZE    = &20;
  REG_SYSTEM_ID     = &24;
  REG_CPU_ERROR     = &26;
  REG_MICRO_BREAK   = &30;
  REG_PIRQ          = &32;
  REG_STACK_LIMIT   = &34;

{ -- bus maps: four bytes per entry, <15:0> in the first word and <21:16> in the
  second ------------------------------------------------------------------------ }

function TBusMap.EntryCount: longint;
begin
  Result := length(FEntries);
end;

function TBusMap.ReadWord(Offset: longint): longint;
begin
  Result := FEntries[Offset shr 2];
  if Offset and 2 <> 0 then
    Result := Result shr 16
  else
    Result := Result and &177777;
end;

procedure TBusMap.State(Archive: TStateArchive);
begin
  Archive.Ints('entries', FEntries);
end;

constructor TUnibusMap.Create;
begin
  inherited Create(nil, 'UBM', &170200, &200);
  SetLength(FEntries, 32);
end;

function TUnibusMap.Translate(Address: longint): longint;
var
  Page: longint;
begin
  Page := Address shr 13 and &37;
  if Page = &37 then
    Result := IOPAGE_22 + Address and &17777
  else
    Result := (FEntries[Page] + Address and &17777) and &17777777;
end;

procedure TUnibusMap.WriteWord(Offset, Value: longint);
var
  Entry: longint;
begin
  Entry := Offset shr 2;
  if Offset and 2 <> 0 then
    FEntries[Entry] := (FEntries[Entry] and &177777) or (Value and &77) shl 16
  else
    FEntries[Entry] := (FEntries[Entry] and &17600000) or (Value and &177776);
end;

constructor TQ22Map.Create;
begin
  inherited Create(nil, 'Q22MAP', &170400, &100);
  SetLength(FEntries, 16);
end;

function TQ22Map.Translate(Address: longint): longint;
begin
  Result := (FEntries[Address shr 18 and &17] + Address and &777777) and &17777777;
end;

procedure TQ22Map.WriteWord(Offset, Value: longint);
var
  Entry: longint;
begin
  Entry := Offset shr 2;
  if Offset and 2 <> 0 then
    FEntries[Entry] := (FEntries[Entry] and &177777) or (Value and &77) shl 16
  else
    FEntries[Entry] := (FEntries[Entry] and &17600000) or Value;
end;

{ -- PSW ---------------------------------------------------------------------- }

constructor TPswWindow.Create(AState: TCpuState; SetsT: boolean);
begin
  inherited Create(nil, 'PSW', &177776, 2);
  FState := AState;
  FSetsT := SetsT;
end;

function TPswWindow.ReadWord(Offset: longint): longint;
begin
  Result := FState.Psw;
end;

procedure TPswWindow.WriteWord(Offset, Value: longint);
begin
  if not FSetsT then
    Value := (Value and not PSW_T) or (FState.Psw and PSW_T);
  FState.LoadPsw(Value);
end;

procedure TPswWindow.State(Archive: TStateArchive);
begin
  Archive.Int('psw', FState.Psw);
end;

{ -- registers at 177740 ------------------------------------------------------- }

constructor TCpuRegisters.Create(AState: TCpuState; MemoryBytes: longint; IsJ11: boolean);
begin
  inherited Create(nil, 'CPU', &177740, &36);
  FState := AState;
  FMemoryBlocks := MemoryBytes shr 6;
  FIsJ11 := IsJ11;
end;

procedure TCpuRegisters.Check(Reg: longint);
var
  Present: boolean;
begin
  if FIsJ11 then
    Present := Reg in [REG_MEMORY_ERROR, REG_CACHE_CONTROL, REG_MAINTENANCE, REG_HIT_MISS,
      REG_CPU_ERROR, REG_PIRQ]
  else
    Present := not (Reg in [&14, &16]);
  if not Present then
    raise EBusAbort.Create(TRAP_NXM, CPUERR_IO_TIMEOUT);
end;

function TCpuRegisters.ReadWord(Offset: longint): longint;
begin
  Check(Offset);
  case Offset of
    REG_HIT_MISS:
      if FIsJ11 then
        Result := &10              { RT-11 and RSX expect something here }
      else
        Result := 0;
    REG_CACHE_CONTROL: Result := FCacheControl;
    REG_LOWER_SIZE: Result := FMemoryBlocks - 1;
    REG_SYSTEM_ID: Result := &011064;   { any serial number will do }
    REG_CPU_ERROR: Result := FState.CpuError;
    REG_MICRO_BREAK: Result := FMicroBreak;
    REG_PIRQ: Result := FState.Pirq;
    REG_STACK_LIMIT: Result := FState.StackLimit;
  else
    Result := 0;
  end;
end;

{ PIRQ contents after a write: request bits <15:9>, plus the number of the highest
  one in both <7:5> and <3:1> }
function EncodePirq(Value: longint): longint;
var
  Requests, Level: longint;
begin
  Requests := Value and &177000;
  Level := 0;
  if Requests <> 0 then
    Level := longint(BsrDWord(Requests)) - 8;
  Result := Requests or Level shl 5 or Level shl 1;
end;

procedure TCpuRegisters.WriteWord(Offset, Value: longint);
begin
  Check(Offset);
  case Offset of
    REG_CACHE_CONTROL: FCacheControl := Value;
    REG_CPU_ERROR: FState.CpuError := 0;          { any write clears it }
    REG_MICRO_BREAK: FMicroBreak := Value and &377;
    REG_PIRQ: FState.Pirq := EncodePirq(Value);
    REG_STACK_LIMIT: FState.StackLimit := Value and &177400;
  end;
end;

procedure TCpuRegisters.WriteByte(Offset, Value: longint);
var
  Reg: longint;
begin
  Reg := Offset and not 1;
  if Reg = REG_CACHE_CONTROL then
    inherited WriteByte(Offset, Value)
  else if not odd(Offset) then
    WriteWord(Reg, Value)
  else if Reg in [REG_PIRQ, REG_STACK_LIMIT, REG_MEMORY_ERROR, REG_CPU_ERROR] then
    WriteWord(Reg, Value shl 8)
  else
    Check(Reg);
end;

procedure TCpuRegisters.Reset;
begin
  FState.Pirq := 0;
  FState.StackLimit := 0;
end;

procedure TCpuRegisters.State(Archive: TStateArchive);
begin
  Archive.Int('cache_control', FCacheControl);
  Archive.Int('micro_break', FMicroBreak);
end;

{ -- switches ------------------------------------------------------------------- }

constructor TSwitchRegister.Create;
begin
  inherited Create(nil, 'SWITCHES', &177570, 2);
end;

function TSwitchRegister.ReadWord(Offset: longint): longint;
begin
  Result := Switches;
end;

procedure TSwitchRegister.WriteWord(Offset, Value: longint);
begin
  Display := Value;
end;

procedure TSwitchRegister.WriteByte(Offset, Value: longint);
begin
  if odd(Offset) then
    Display := (Display and &377) or Value shl 8
  else
    Display := (Display and &177400) or Value;
end;

procedure TSwitchRegister.State(Archive: TStateArchive);
begin
  Archive.Int('switches', Switches);
  Archive.Int('display', Display);
end;

{ -- DMA ------------------------------------------------------------------------- }

constructor TDmaPort.Create(ABoard: TSystemBoard; UseMap: boolean);
begin
  FBoard := ABoard;
  FUseMap := UseMap;
end;

function TDmaPort.Physical(Address: longint): longint;
var
  Map: TBusMap;
begin
  inc(FBoard.CyclesUsed);
  Map := FBoard.BusMap;
  if FUseMap and (Map <> nil)
    and ((Map is TQ22Map) or (FBoard.Mmu.Registers.Mmr3 and MMR3_BME <> 0)) then
    Result := Map.Translate(Address)
  else
    Result := Address and FBoard.FAddressMask;
end;

function TDmaPort.ReadWord(Address: longint): longint;
begin
  Result := FBoard.PhysicalReadWord(Physical(Address));
end;

procedure TDmaPort.WriteWord(Address, Value: longint);
begin
  FBoard.PhysicalWriteWord(Physical(Address), Value);
end;

function TDmaPort.ReadByte(Address: longint): longint;
begin
  Result := FBoard.PhysicalReadByte(Physical(Address));
end;

procedure TDmaPort.WriteByte(Address, Value: longint);
begin
  FBoard.PhysicalWriteByte(Physical(Address), Value);
end;

{ -- TSystemBoard ------------------------------------------------------------------ }

constructor TSystemBoard.Create(const AProfile: TMachineProfile; AClock: TSystemClock;
  RamWords: longint);
var
  Limit, i: longint;
  IsJ11: boolean;
begin
  Profile := AProfile;
  Clock := AClock;
  FAddressMask := 1 shl Profile.PhysicalBits - 1;
  FTolerant := Profile.BusErrorModel = bemLsi11Tolerant;
  FModifyPa := -1;
  if Profile.PhysicalBits > 18 then
  begin
    FIoBase := 1 shl Profile.PhysicalBits - IOPAGE_SIZE;
    Limit := FIoBase shr 1;
  end
  else
  begin
    FIoBase := IOPAGE_BASE;
    Limit := &177600 shr 1;
  end;
  if RamWords = 0 then
  begin
    RamWords := Profile.MaxRamWords;
    if RamWords > Limit then
      RamWords := Limit;
  end;
  SetLength(Ram, RamWords);
  FRamLimit := RamWords * 2;
  if FRamLimit > FIoBase then
    FRamLimit := FIoBase;

  Backplane := TBackplane.Create;
  State := TCpuState.Create(Profile.HasMmu, Profile.PswMask);
  { The LSI-11 has no PSW address, only MTPS and MFPS; software probes for this. }
  if not (capMps in Profile.Caps) or Profile.HasMmu then
    AttachWindow(TPswWindow.Create(State, Profile.PswWriteSetsT));
  if Profile.HasMmu then
  begin
    IsJ11 := Profile.BusErrorModel = bemDcj11Strict;
    if IsJ11 then
      Mmu := TMmu.Create(J11_MMU, State)
    else
      Mmu := TMmu.Create(KB11_MMU, State);
    AttachWindow(TMmr012Window.Create(Mmu));
    AttachWindow(TMmr3Window.Create(Mmu));
    for i := low(PageRegisterWindows) to high(PageRegisterWindows) do
      with PageRegisterWindows[i] do
        AttachWindow(TPageRegisterWindow.Create(Mmu, Base, First, IsPar));
    if Profile.Bus = busUnibus then
      BusMap := TUnibusMap.Create
    else
      BusMap := TQ22Map.Create;
    AttachWindow(BusMap);
    CpuRegisters := TCpuRegisters.Create(State, RamWords * 2, IsJ11);
    AttachWindow(CpuRegisters);
  end;
  if Profile.HasSwitchRegister then
  begin
    SwitchRegister := TSwitchRegister.Create;
    AttachWindow(SwitchRegister);
  end;
  DmaPort := TDmaPort.Create(self, true);
  MassbusPort := TDmaPort.Create(self, false);
  State.R[PC] := Profile.PowerOnPc;
end;

destructor TSystemBoard.Destroy;
var
  i: integer;
begin
  for i := 0 to high(FWindows) do
    FWindows[i].Free;
  DmaPort.Free;
  MassbusPort.Free;
  Mmu.Free;
  State.Free;
  Backplane.Free;
  inherited;
end;

function TSystemBoard.GetWindowCount: integer;
begin
  Result := length(FWindows);
end;

function TSystemBoard.GetWindow(Index: integer): TBusDevice;
begin
  Result := FWindows[Index];
end;

procedure TSystemBoard.AttachWindow(Device: TBusDevice);
var
  i, First: longint;
begin
  First := Device.Base - IOPAGE_BASE;
  for i := First to First + Device.WindowSize - 1 do
    if FOwner[i] <> nil then
      raise EUserError.CreateFmt('%s and %s have the same bus address %s',
        [Device.Name, FOwner[i].Name, OctStr(i + IOPAGE_BASE, 6)]);
  for i := First to First + Device.WindowSize - 1 do
    FOwner[i] := Device;
  SetLength(FWindows, length(FWindows) + 1);
  FWindows[high(FWindows)] := Device;
end;

procedure TSystemBoard.AttachDevice(Device: TBusDevice);
begin
  AttachWindow(Device);
  Backplane.Attach(Device);
end;

function TSystemBoard.IsAssigned(IoAddress: longint): boolean;
begin
  Result := FOwner[IoAddress - IOPAGE_BASE] <> nil;
end;

procedure TSystemBoard.ResetCpuRegisters;
begin
  if Mmu <> nil then
    Mmu.Reset;
  if CpuRegisters <> nil then
    CpuRegisters.Reset;
end;

{ -- physical addresses ------------------------------------------------------------ }

procedure TSystemBoard.NoMemory(IsWord: boolean; Pa: longint);
begin
  if IsWord and odd(Pa) then
    raise EBusAbort.Create(TRAP_ODD, CPUERR_ODD);
  raise EBusAbort.Create(TRAP_NXM, CPUERR_NXM);
end;

function TSystemBoard.Resolve(IoAddress: longint): TBusDevice;
begin
  Result := nil;
  if IoAddress < IOPAGE_BASE + IOPAGE_SIZE then
    Result := FOwner[IoAddress - IOPAGE_BASE];
  if Result = nil then
    raise EBusAbort.Create(TRAP_NXM, CPUERR_IO_TIMEOUT);
  Backplane.Changed := true;
end;

{ Offset in the boot PROM, or -1 }
function TSystemBoard.RomOffset(IoAddress: longint): longint;
begin
  Result := IoAddress - RomBase;
  if (Result < 0) or (Result >= length(Rom) * 2)
    or ((Result >= ROM_WINDOW) and IsAssigned(IoAddress)) then
    Result := -1;
end;

function TSystemBoard.SlowReadWord(Pa: longint): longint;
var
  Address, Offset: longint;
  Device: TBusDevice;
begin
  Pa := Pa and FAddressMask;
  if Pa < FRamLimit then
    exit(Ram[Pa shr 1]);
  if Pa < FIoBase then
    NoMemory(true, Pa);
  Address := IOPAGE_BASE + Pa - FIoBase;
  Offset := RomOffset(Address);
  if Offset >= 0 then
    exit(Rom[Offset shr 1]);
  Device := Resolve(Address);
  Result := Device.ReadWord(Address - Device.Base) and &177777;
end;

procedure TSystemBoard.SlowWriteWord(Pa, Value: longint);
var
  Address: longint;
  Device: TBusDevice;
begin
  Pa := Pa and FAddressMask;
  if Pa < FRamLimit then
  begin
    Ram[Pa shr 1] := Value;
    exit;
  end;
  if Pa < FIoBase then
    NoMemory(true, Pa);
  Address := IOPAGE_BASE + Pa - FIoBase;
  if RomOffset(Address) >= 0 then
    exit;                                  { a PROM ignores writes }
  Device := Resolve(Address);
  Device.WriteWord(Address - Device.Base, Value);
end;

function TSystemBoard.SlowReadByte(Pa: longint): longint;
var
  Address, Offset: longint;
  Device: TBusDevice;
begin
  Pa := Pa and FAddressMask;
  if Pa < FRamLimit then
    exit(PByte(@Ram[0])[Pa]);
  if Pa < FIoBase then
    NoMemory(false, Pa);
  Address := IOPAGE_BASE + Pa - FIoBase;
  Offset := RomOffset(Address);
  if Offset >= 0 then
    exit(PByte(@Rom[0])[Offset]);
  Device := Resolve(Address);
  Result := Device.ReadByte(Address - Device.Base) and &377;
end;

procedure TSystemBoard.SlowWriteByte(Pa, Value: longint);
var
  Address: longint;
  Device: TBusDevice;
begin
  Pa := Pa and FAddressMask;
  if Pa < FRamLimit then
  begin
    PByte(@Ram[0])[Pa] := Value;
    exit;
  end;
  if Pa < FIoBase then
    NoMemory(false, Pa);
  Address := IOPAGE_BASE + Pa - FIoBase;
  if RomOffset(Address) >= 0 then
    exit;
  Device := Resolve(Address);
  Device.WriteByte(Address - Device.Base, Value);
end;

{ The emulator needs a little-endian host for these, as every current one is. The
  PDP-11 keeps the low byte of a word at the even address too. }

function TSystemBoard.PhysicalReadWord(Pa: longint): longint;
begin
  if Pa < FRamLimit then
    Result := PWord(PByte(Ram) + Pa and not 1)^
  else
    Result := SlowReadWord(Pa);
end;

procedure TSystemBoard.PhysicalWriteWord(Pa, Value: longint);
begin
  if Pa < FRamLimit then
    PWord(PByte(Ram) + Pa and not 1)^ := Value
  else
    SlowWriteWord(Pa, Value);
end;

function TSystemBoard.PhysicalReadByte(Pa: longint): longint;
begin
  if Pa < FRamLimit then
    Result := PByte(Ram)[Pa]
  else
    Result := SlowReadByte(Pa);
end;

procedure TSystemBoard.PhysicalWriteByte(Pa, Value: longint);
begin
  if Pa < FRamLimit then
    PByte(Ram)[Pa] := Value
  else
    SlowWriteByte(Pa, Value);
end;

{ -- the CPU's addresses -------------------------------------------------------------- }

function TSystemBoard.OddAddress(Va: longint): longint;
begin
  if not FTolerant then
    raise EBusAbort.Create(TRAP_ODD, CPUERR_ODD);
  Result := Va - 1;
end;

function TSystemBoard.MapVa(Va, Mode: longint; ISpace, IsWrite: boolean): longint;
begin
  if Mmu = nil then
    Result := Va
  else
    Result := Mmu.Translate(Va and &177777, Mode, ISpace, IsWrite);
end;

function TSystemBoard.FetchWord(Va: longint): longint;
begin
  Result := ReadWord(Va, true);
end;

function TSystemBoard.ReadWord(Va: longint; ISpace: boolean): longint;
begin
  inc(CyclesUsed);
  if odd(Va) then
    Va := OddAddress(Va);
  Result := PhysicalReadWord(MapVa(Va, State.Psw shr 14, ISpace, false));
end;

procedure TSystemBoard.WriteWord(Va, Value: longint; ISpace: boolean);
begin
  inc(CyclesUsed);
  if odd(Va) then
    Va := OddAddress(Va);
  PhysicalWriteWord(MapVa(Va, State.Psw shr 14, ISpace, true), Value);
end;

function TSystemBoard.ReadByte(Va: longint; ISpace: boolean): longint;
begin
  inc(CyclesUsed);
  Result := PhysicalReadByte(MapVa(Va, State.Psw shr 14, ISpace, false));
end;

procedure TSystemBoard.WriteByte(Va, Value: longint; ISpace: boolean);
begin
  inc(CyclesUsed);
  PhysicalWriteByte(MapVa(Va, State.Psw shr 14, ISpace, true), Value);
end;

function TSystemBoard.ReadModifyWord(Va: longint; ISpace: boolean): longint;
var
  Pa: longint;
begin
  inc(CyclesUsed);
  if odd(Va) then
    Va := OddAddress(Va);
  Pa := MapVa(Va, State.Psw shr 14, ISpace, true);
  if Pa < FRamLimit then
  begin
    FModifyPa := Pa;
    Result := PWord(PByte(Ram) + Pa)^;
  end
  else
  begin
    FModifyPa := -1;
    Result := SlowReadWord(Pa);
  end;
end;

procedure TSystemBoard.WriteModifiedWord(Va, Value: longint; ISpace: boolean);
begin
  if FModifyPa >= 0 then
  begin
    inc(CyclesUsed);
    PWord(PByte(Ram) + FModifyPa)^ := Value;
  end
  else
    WriteWord(Va, Value, ISpace);
end;

function TSystemBoard.ReadModifyByte(Va: longint; ISpace: boolean): longint;
var
  Pa: longint;
begin
  inc(CyclesUsed);
  Pa := MapVa(Va, State.Psw shr 14, ISpace, true);
  if Pa < FRamLimit then
  begin
    FModifyPa := Pa;
    Result := PByte(Ram)[Pa];
  end
  else
  begin
    FModifyPa := -1;
    Result := SlowReadByte(Pa);
  end;
end;

procedure TSystemBoard.WriteModifiedByte(Va, Value: longint; ISpace: boolean);
begin
  if FModifyPa >= 0 then
  begin
    inc(CyclesUsed);
    PByte(Ram)[FModifyPa] := Value;
  end
  else
    WriteByte(Va, Value, ISpace);
end;

function TSystemBoard.ReadWordMode(Va, Mode: longint; ISpace: boolean): longint;
begin
  inc(CyclesUsed);
  if odd(Va) then
    Va := OddAddress(Va);
  Result := PhysicalReadWord(MapVa(Va, Mode, ISpace, false));
end;

procedure TSystemBoard.WriteWordMode(Va, Value, Mode: longint; ISpace: boolean);
begin
  inc(CyclesUsed);
  if odd(Va) then
    Va := OddAddress(Va);
  PhysicalWriteWord(MapVa(Va, Mode, ISpace, true), Value);
end;

function TSystemBoard.ExamineWord(Va: longint; ISpace: boolean): longint;
var
  Saved: TMmuRegisters;
  Requests: longint;
begin
  if Mmu = nil then
    exit(ReadWord(Va, ISpace));
  Saved := Mmu.Registers;
  Requests := State.TrapRequests;
  try
    Result := ReadWord(Va, ISpace);
  finally
    Mmu.Registers := Saved;
    State.TrapRequests := Requests;
  end;
end;

end.
