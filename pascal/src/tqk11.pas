{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ TQK11: a TK50 or TU81 magnetic tape on the Q-Bus, at 174500 (11/94).

    174500 IP  write: initialise; read: look for commands
    174502 SA  status (read), initialisation data (write)

  The host and the controller talk through rings of descriptors in memory (the UQSSP
  protocol). A descriptor gives the address of a packet; its OWN bit says whose turn it
  is. The packets hold TMSCP commands and their responses. Before that, a dialogue in
  four steps through SA tells the controller the interrupt vector, the size of the rings
  and their address.

  Every word that the controller reads or writes takes one bus cycle. Its work is
  therefore cut up into phases. A phase is a row of transfers of one kind, and Tick does
  one of them; when the row is finished, PhaseDone decides what comes next.

  Counterpart of pdp11/devices/tqk11.py. }
unit Tqk11;

{$mode objfpc}{$H+}

interface

uses SysUtils, Math, SystemClock, Bus, StateIO, DiskImages;

const
  TQK11_BASE = &174500;

  PACKET_WORDS = 32;

type
  { Two words of UQSSP header, then the TMSCP packet }
  TPacket = array[0..PACKET_WORDS - 1] of longint;
  TPacketList = array of TPacket;

  { The order, from 1, is that of the snapshots. }
  TPortState = (psNone, psStep1, psStep1Wrap, psStep2, psStep3, psPurge, psPoll, psStep4, psUp);

  TPhase = (phIdle, phClearRings, phCommandDescriptor, phCommandPacket, phReleaseCommand,
    phToMemory, phFromMemory, phCompare, phResponseDescriptor, phResponsePacket,
    phReleaseResponse, phRingFlag);

  TRing = record
    FlagOffset: longint;               { of its interrupt flag, from the start of the rings }
    Address, Size, Index: int64;       { in bytes }
  end;

  TTqk11 = class(TBusDevice)
  private
    FDma: TDmaHost;
    FTape: TTapeImage;                 { nil: no tape }
    FWritable: boolean;
    FModel: longint;
    { -- the dialogue }
    FPort: TPortState;
    FSa, FWritten, FStep1: longint;
    FComm: int64;                      { address of the rings }
    FPurge: longint;
    FVector: longint;
    FInterrupt: boolean;
    FCommands, FResponses: TRing;
    { -- work in progress }
    FPhase: TPhase;
    FStep, FStepCount: int64;
    FAddress: int64;                   { of this phase's first transfer }
    FDescriptor, FOldDescriptor: longword;
    FFlagOfCommands: boolean;          { phRingFlag is about the command ring }
    FPacket: TPacket;
    FStatus, FEndFlags, FRecordSize, FResponseSize: longint;
    FRecord: TBytes;
    { -- work that is waiting }
    FDelayed: TPacketList;             { until the tape is up to speed }
    FReady: TPacketList;               { until the controller is free }
    FHeldBack: TPacketList;            { responses, until the host offers room }
    procedure Initialise;
    procedure Fatal(Code: longint);
    procedure RequestInterrupt;
    procedure DialogueStep(Value: longint);
    procedure Step4;
    procedure Enter(Phase: TPhase; Address, Count: int64);
    procedure PhaseDone;
    procedure NextJob;
    procedure ReleaseStep;
    procedure StepRing(var Ring: TRing);
    procedure CommandArrived;
    procedure Execute;
    procedure Position;
    procedure DescribeUnit(UnitNumber: longint; Online: boolean);
    procedure ReadTape(Opcode: longint; ByteCount, Buffer: int64);
    procedure DataMoved(Failed: boolean);
    procedure Respond;
    procedure PrepareResponse(Opcode: longint);
  protected
    procedure HandleEvent(Kind: TEventKind); override;
  public
    constructor Create(AClock: TSystemClock; ADma: TDmaHost; ATape: TTapeImage);
    procedure Reset; override;
    function ReadWord(Offset: longint): longint; override;
    procedure WriteWord(Offset, Value: longint); override;
    procedure Tick; override;
    procedure GetRequests(var Requests: TInterruptRequests); override;
    procedure Acknowledge(Vector: longint); override;
    procedure State(Archive: TStateArchive); override;
  end;

implementation

uses EmuErrors, Tm11;

const
  { SA, from the controller }
  SA_ERROR = $8000;
  SA_STEP4 = $4000;
  SA_STEP3 = $2000;
  SA_STEP2 = $1000;
  SA_STEP1 = $0800;
  SA_Q22   = $0200;
  SA_MAPS  = $0040;
  { and from the host, in step 1 }
  S1_VALID = $8000;
  S1_WRAP  = $4000;
  S1_IE    = $0080;

  FLAG_COMMANDS  = -4;
  FLAG_RESPONSES = -2;

  DESC_OWN     = $80000000;       { the controller's turn }
  DESC_FLAG    = $40000000;
  DESC_ADDRESS = $003FFFFE;

  { Fatal errors }
  PE_QUEUE_READ  = 6;
  PE_CONNECTION  = 14;
  PE_PROTOCOL    = 20;
  PE_PURGE       = 21;

  { Words of a packet }
  PK_LENGTH     = 0;
  PK_CONNECTION = 1;
  PK_UNIT       = 4;
  PK_OPCODE     = 6;              { in a response also the end flags, <15:8> }
  PK_MODIFIERS  = 7;              { in a response: status }
  PK_COUNT      = 8;              { two words }
  PK_BUFFER     = 10;             { two words }
  PK_POSITION   = 16;             { two words }
  PK_RECORD     = 18;             { two words }

  CONNECTION_TMSCP = 1;
  CONNECTION_DUP   = 2;

  { The host starts with one credit and pays one for each command. A response gives it
    back; the response to the first command of a driver, SET CONTROLLER, gives more, so
    that several commands can be under way. }
  CREDIT         = 1;
  FIRST_CREDITS  = 14;

  OP_ABORT       = 1;
  OP_COMMAND_STATUS = 2;
  OP_UNIT_STATUS = 3;
  OP_SET_CONTROLLER = 4;
  OP_AVAILABLE   = 8;
  OP_ONLINE      = 9;
  OP_SET_UNIT    = 10;
  OP_DETERMINE_ACCESS = 11;
  OP_ACCESS      = 16;
  OP_ERASE       = 18;
  OP_FLUSH       = 19;
  OP_ERASE_GAP   = 22;
  OP_COMPARE     = 32;
  OP_READ        = 33;
  OP_WRITE       = 34;
  OP_WRITE_MARK  = 36;
  OP_REPOSITION  = 37;
  OP_END         = $80;
  TapeCommands = [OP_ACCESS, OP_COMPARE, OP_READ, OP_WRITE, OP_WRITE_MARK, OP_ERASE_GAP,
    OP_ERASE, OP_REPOSITION];
  WriteCommands = [OP_WRITE, OP_WRITE_MARK, OP_ERASE_GAP, OP_ERASE];

  MD_REWIND  = 2;
  MD_OBJECTS = 4;                 { the first count is of records and marks alike }
  MD_REVERSE = 8;

  EF_END_OF_TAPE = $08;
  EF_EXCEPTION   = $10;
  EF_LOGGED      = $20;

  ST_COMMAND     = 1;
  ST_OFFLINE     = 3 + 1 shl 5;
  ST_PROTECTED   = 6 + 256 shl 5;
  ST_COMPARE     = 7;
  ST_NO_MEMORY   = 9 + 3 shl 5;
  ST_AT_START    = 13;
  ST_TAPE_MARK   = 14;
  ST_LONG_RECORD = 16;
  BAD_OPCODE     = 8 shl 8;
  BAD_COUNT      = 12 shl 8;

  MODEL_TU81   = 8;
  CLASS_TAPE   = 3;
  FORMAT_TK50  = $0200;
  MAX_TRANSFER = 1 shl 16;
  UNIT_REMOVABLE = $0080;
  UNIT_PROTECTED = $2000;
  UNIT_AT_START  = $0040;

  LEVEL = 5;

constructor TTqk11.Create(AClock: TSystemClock; ADma: TDmaHost; ATape: TTapeImage);
begin
  inherited Create(AClock, 'TQK11', TQK11_BASE, 4);
  FDma := ADma;
  FTape := ATape;
  FWritable := true;
  FModel := MODEL_TU81;
  Initialise;
end;

procedure TTqk11.Reset;
begin
  Initialise;
end;

{ Start again with step 1 of the dialogue. }
procedure TTqk11.Initialise;
begin
  FClock.CancelOwnedBy(self);
  FPort := psStep1;
  FSa := SA_STEP1 or SA_Q22 or SA_MAPS;
  FWritten := 0;
  FStep1 := 0;
  FComm := 0;
  FPurge := 0;
  FVector := 0;
  FCommands := default(TRing);
  FCommands.FlagOffset := FLAG_COMMANDS;
  FResponses := default(TRing);
  FResponses.FlagOffset := FLAG_RESPONSES;
  FInterrupt := false;
  FDelayed := nil;
  FReady := nil;
  FHeldBack := nil;
  FPhase := phIdle;
  DmaRequest := false;
end;

{ -- registers and the dialogue ------------------------------------------------------------- }

function TTqk11.ReadWord(Offset: longint): longint;
begin
  if Offset <> 0 then
    exit(FSa);
  Result := 0;
  if FPort = psPoll then
    Step4
  else if (FPort = psUp) and (FPhase = phIdle) then
    Enter(phCommandDescriptor, FCommands.Address + FCommands.Index, 2);
end;

procedure TTqk11.WriteWord(Offset, Value: longint);
begin
  if Offset = 0 then
    Initialise
  else
    DialogueStep(Value);
end;

procedure TTqk11.RequestInterrupt;
begin
  if (FStep1 and S1_IE <> 0) and (FVector <> 0) then
    FInterrupt := true;
end;

procedure TTqk11.DialogueStep(Value: longint);
begin
  FWritten := Value;
  case FPort of
    psStep1:
      if Value and S1_VALID <> 0 then
      begin
        FSa := Value;
        if Value and S1_WRAP <> 0 then
        begin
          FPort := psStep1Wrap;               { from now on, repeat everything }
          exit;
        end;
        FStep1 := Value;
        FVector := (Value and $7F) shl 2;
        FSa := SA_STEP2 or Value shr 8;          { the high byte comes back }
        FPort := psStep2;
        RequestInterrupt;
      end;
    psStep1Wrap: FSa := Value;
    psStep2:
      begin
        FComm := Value and $FFFE;
        FPurge := Value and 1;
        FSa := SA_STEP3 or (FStep1 and $FF);
        FPort := psStep3;
        RequestInterrupt;
      end;
    psStep3:
      begin
        FComm := FComm or int64(Value and $7FFF) shl 16;
        if Value and $8000 <> 0 then
        begin
          FSa := 0;
          FPort := psPurge;
        end
        else
          Step4;
      end;
    psPurge:
      if Value <> 0 then
        Fatal(PE_PURGE)
      else
        FPort := psPoll;
    psStep4:
      if odd(Value) then
      begin
        FPort := psUp;
        FSa := 0;
      end;
  end;
end;

{ Set up the rings, responses first, and clear them. }
procedure TTqk11.Step4;
begin
  FResponses.Address := FComm;
  FResponses.Size := 4 shl (FStep1 shr 8 and 7);
  FResponses.Index := 0;
  FCommands.Address := FComm + FResponses.Size;
  FCommands.Size := 4 shl (FStep1 shr 11 and 7);
  FCommands.Index := 0;
  Enter(phClearRings, FComm + FLAG_COMMANDS, (FCommands.Size + FResponses.Size) div 2);
  FSa := SA_STEP4 or FModel shl 4 or 1;
  FPort := psStep4;
  RequestInterrupt;
end;

procedure TTqk11.Fatal(Code: longint);
begin
  FSa := SA_ERROR or Code;
  Note(Format('TQK11: fatal port error %d', [Code]));
end;

{ -- phases ------------------------------------------------------------------------------------ }

procedure TTqk11.Enter(Phase: TPhase; Address, Count: int64);
begin
  FPhase := Phase;
  FAddress := Address;
  FStep := 0;
  FStepCount := Count;
  DmaRequest := true;
  if Count <= 0 then
    PhaseDone;
end;

procedure TTqk11.Tick;
var
  Address: longint;

  function ReadHalf(Old: longword): longword;
  begin
    Result := longword(FDma.ReadWord(Address));
    if FStep = 1 then
      Result := Old or Result shl 16;
  end;

begin
  if FPhase in [phToMemory, phFromMemory, phCompare] then
    Address := (FAddress + FStep) and &17777777
  else
    Address := (FAddress + 2 * FStep) and &17777777;
  try
    case FPhase of
      phClearRings: FDma.WriteWord(Address, 0);
      phCommandDescriptor, phResponseDescriptor: FDescriptor := ReadHalf(FDescriptor);
      phCommandPacket: FPacket[FStep] := FDma.ReadWord(Address);
      phResponsePacket: FDma.WriteWord(Address, FPacket[FStep]);
      phReleaseCommand, phReleaseResponse: ReleaseStep;
      phRingFlag: FDma.WriteWord(Address, 1);
      phToMemory: FDma.WriteByte(Address, FRecord[FStep]);
      phFromMemory: FRecord[FStep] := FDma.ReadByte(Address);
      phCompare:
        if FDma.ReadByte(Address) <> FRecord[FStep] then
        begin
          FStatus := ST_COMPARE;
          FEndFlags := FEndFlags or EF_EXCEPTION;
          FStep := FStepCount - 1;                 { no need to go on }
        end;
    end;
  except
    { There is no memory at that address. A write to a ring or a packet that fails goes
      unnoticed. }
    on EBusAbort do
      case FPhase of
        phCommandDescriptor, phCommandPacket, phResponseDescriptor:
          begin
            Fatal(PE_QUEUE_READ);
            NextJob;
            exit;
          end;
        phToMemory, phFromMemory, phCompare:
          begin
            DataMoved(true);
            exit;
          end;
      end;
  end;
  inc(FStep);
  if FStep >= FStepCount then
    PhaseDone;
end;

{ Give a descriptor back to the host: read it once more, to see whether the host had
  offered it, and write it with OWN clear. }
procedure TTqk11.ReleaseStep;
var
  Address: longint;
  Value: longword;
begin
  Address := (FAddress + 2 * (FStep and 1)) and &17777777;
  Value := (FDescriptor and not DESC_OWN) or DESC_FLAG;
  case FStep of
    0: FOldDescriptor := FDma.ReadWord(Address);
    1: FOldDescriptor := FOldDescriptor or longword(FDma.ReadWord(Address)) shl 16;
    2: FDma.WriteWord(Address, Value and $FFFF);
    3: FDma.WriteWord(Address, Value shr 16);
  end;
end;

procedure TTqk11.StepRing(var Ring: TRing);
begin
  Ring.Index := (Ring.Index + 4) and (Ring.Size - 1);
end;

procedure TTqk11.PhaseDone;
begin
  case FPhase of
    phClearRings: NextJob;
    phCommandDescriptor:
      if FDescriptor and DESC_OWN = 0 then
        NextJob                                    { no command }
      else
        Enter(phCommandPacket, int64(FDescriptor and DESC_ADDRESS) - 4, PACKET_WORDS);
    phCommandPacket: Enter(phReleaseCommand, FCommands.Address + FCommands.Index, 4);
    phReleaseCommand:
      begin
        StepRing(FCommands);
        if (FCommands.Size <= 4) or (FOldDescriptor and DESC_OWN <> 0) then
        begin
          FFlagOfCommands := true;
          Enter(phRingFlag, FComm + FCommands.FlagOffset, 1);
        end
        else
          CommandArrived;
      end;
    phResponseDescriptor:
      if FDescriptor and DESC_OWN = 0 then
      begin
        Insert(FPacket, FHeldBack, length(FHeldBack));
        NextJob;
      end
      else
        Enter(phResponsePacket, int64(FDescriptor and DESC_ADDRESS) - 4,
          (FPacket[PK_LENGTH] + 4) div 2);
    phResponsePacket: Enter(phReleaseResponse, FResponses.Address + FResponses.Index, 4);
    phReleaseResponse:
      begin
        StepRing(FResponses);
        if (FResponses.Size <= 4) or (FOldDescriptor and DESC_OWN <> 0) then
        begin
          FFlagOfCommands := false;
          Enter(phRingFlag, FComm + FResponses.FlagOffset, 1);
        end
        else
          NextJob;
      end;
    phRingFlag:
      begin
        if FVector <> 0 then
          FInterrupt := true;
        if FFlagOfCommands then
          CommandArrived
        else
          NextJob;
      end;
    phToMemory, phFromMemory, phCompare: DataMoved(false);
  end;
end;

{ The controller is free: do what has been waiting for that. }
procedure TTqk11.NextJob;
begin
  FPhase := phIdle;
  DmaRequest := false;
  if FReady <> nil then
  begin
    FPacket := FReady[0];
    Delete(FReady, 0, 1);
    Execute;
  end
  else if FHeldBack <> nil then
  begin
    FPacket := FHeldBack[0];
    Delete(FHeldBack, 0, 1);
    Respond;
  end;
end;

{ -- commands ------------------------------------------------------------------------------------- }

procedure TTqk11.CommandArrived;
begin
  if FPacket[PK_CONNECTION] shr 4 and 15 <> 0 then
  begin
    Fatal(PE_PROTOCOL);
    NextJob;
  end
  else if FPacket[PK_CONNECTION] shr 8 = CONNECTION_DUP then
  begin
    FStatus := ST_COMMAND or BAD_OPCODE;
    FEndFlags := 0;
    FResponseSize := 12;
    PrepareResponse(0);
    Respond;
  end
  else if FPacket[PK_CONNECTION] shr 8 <> CONNECTION_TMSCP then
  begin
    Fatal(PE_CONNECTION);
    NextJob;
  end
  else if FPacket[PK_OPCODE] and $FF in TapeCommands then
  begin
    Insert(FPacket, FDelayed, length(FDelayed));
    FClock.Schedule(RECORD_CYCLES, self, evCommandReady);
    NextJob;
  end
  else
    Execute;
end;

{ The tape has come up to speed for the first command that waits for it. }
procedure TTqk11.HandleEvent(Kind: TEventKind);
begin
  Insert(FDelayed[0], FReady, length(FReady));
  Delete(FDelayed, 0, 1);
  if FPhase = phIdle then
    NextJob;
end;

procedure TTqk11.Execute;
var
  Opcode, UnitNumber: longint;
  ByteCount, Buffer: int64;
  Online: boolean;
begin
  Opcode := FPacket[PK_OPCODE] and $FF;
  UnitNumber := FPacket[PK_UNIT] and $FF;
  ByteCount := FPacket[PK_COUNT] or int64(FPacket[PK_COUNT + 1]) shl 16;
  Buffer := FPacket[PK_BUFFER] or int64(FPacket[PK_BUFFER + 1]) shl 16;
  Online := (FTape <> nil) and (UnitNumber = 0);
  FStatus := 0;
  FEndFlags := 0;
  FRecordSize := 0;
  FResponseSize := 36;
  if (Opcode in TapeCommands) and not Online then
  begin
    FStatus := ST_OFFLINE;
    FEndFlags := EF_EXCEPTION;
  end
  else if (Opcode in WriteCommands) and not FWritable then
  begin
    FStatus := ST_PROTECTED;
    FEndFlags := EF_EXCEPTION;
  end
  else
    case Opcode of
      OP_SET_CONTROLLER: FResponseSize := 32;
      OP_UNIT_STATUS, OP_ONLINE, OP_SET_UNIT:
        begin
          FResponseSize := 44;
          DescribeUnit(UnitNumber, Online);
        end;
      OP_AVAILABLE, OP_DETERMINE_ACCESS: FResponseSize := 12;
      OP_ABORT: FResponseSize := 16;
      OP_COMMAND_STATUS: FResponseSize := 20;
      OP_FLUSH: FResponseSize := 32;
      OP_READ, OP_ACCESS, OP_COMPARE:
        begin
          ReadTape(Opcode, ByteCount, Buffer);
          exit;
        end;
      OP_WRITE:
        if ByteCount > MAX_TRANSFER then
          FStatus := ST_COMMAND or BAD_COUNT
        else
        begin
          FRecord := nil;
          SetLength(FRecord, ByteCount);
          Enter(phFromMemory, Buffer, ByteCount);
          exit;
        end;
      OP_WRITE_MARK:
        begin
          FResponseSize := 32;
          FTape.WriteMark;
        end;
      OP_ERASE_GAP: FResponseSize := 12;
      OP_ERASE:
        begin
          FResponseSize := 12;
          FTape.WriteMark;                         { two marks: the end of the tape }
          FTape.WriteMark;
        end;
      OP_REPOSITION:
        begin
          FResponseSize := 32;
          Position;
        end;
    else
      FStatus := ST_COMMAND or BAD_OPCODE;
      FResponseSize := 12;
    end;
  PrepareResponse(Opcode);
  Respond;
end;

procedure SetLong(var Packet: TPacket; Index: integer; Value: int64);
begin
  Packet[Index] := Value and $FFFF;
  Packet[Index + 1] := Value shr 16 and $FFFF;
end;

{ Rewind; or skip a number of tape marks with everything before them, and then a number
  of records, which ends early at a tape mark. The response says how many of each. }
procedure TTqk11.Position;
var
  Records, Marks, RecordsLeft, MarksLeft: int64;
  Modifiers: longint;

  { False: the tape goes no further. }
  function Skip(out Kind: TTapeStep): boolean;
  var
    Data: TBytes;
  begin
    if Modifiers and MD_REVERSE <> 0 then
      Kind := FTape.SpaceBack(Data)
    else
      Kind := FTape.ReadForward(Data);
    Result := Kind <> tsEnd;
    if not Result and (Modifiers and MD_REVERSE <> 0) then
      FStatus := ST_AT_START;
  end;

var
  Kind: TTapeStep;
begin
  Modifiers := FPacket[PK_MODIFIERS];
  RecordsLeft := FPacket[8] or int64(FPacket[9]) shl 16;
  MarksLeft := FPacket[10] or int64(FPacket[11]) shl 16;
  Records := 0;
  Marks := 0;
  if Modifiers and MD_REWIND <> 0 then
    FTape.Rewind;
  if Modifiers and MD_OBJECTS <> 0 then
    while (Records + Marks < RecordsLeft) and Skip(Kind) do
      if Kind = tsMark then
        inc(Marks)
      else
        inc(Records)
  else
  begin
    while (Marks < MarksLeft) and Skip(Kind) do
      if Kind = tsMark then
        inc(Marks);
    if Marks = MarksLeft then
      while (Records < RecordsLeft) and (FStatus = 0) and Skip(Kind) do
        if Kind = tsRecord then
          inc(Records)
        else
        begin
          inc(Marks);
          FStatus := ST_TAPE_MARK;
        end;
  end;
  if FStatus <> 0 then
    FEndFlags := FEndFlags or EF_EXCEPTION;
  SetLong(FPacket, 8, Records);
  SetLong(FPacket, 10, Marks);
end;

procedure TTqk11.DescribeUnit(UnitNumber: longint; Online: boolean);
var
  Flags: longint;
begin
  Flags := 0;
  if Online then
  begin
    Flags := UNIT_REMOVABLE;
    if not FWritable then
      Flags := Flags or UNIT_PROTECTED;
    if FTape.AtStart then
      Flags := Flags or UNIT_AT_START;
  end;
  FPacket[8] := UnitNumber;
  FPacket[9] := Flags;
  FPacket[12] := UnitNumber;                       { identifier: 64 bits }
  FPacket[13] := 0;
  FPacket[14] := 0;
  FPacket[15] := CLASS_TAPE shl 8 or FModel;
  FPacket[16] := 0;                                { medium }
  FPacket[17] := 0;
  FPacket[18] := FORMAT_TK50;
  FPacket[19] := 0;                                { speed }
  SetLong(FPacket, 20, MAX_TRANSFER);
  FPacket[22] := 0;
end;

procedure TTqk11.ReadTape(Opcode: longint; ByteCount, Buffer: int64);
var
  Count: int64;
begin
  SetLong(FPacket, PK_COUNT, 0);                   { until there is a record }
  case FTape.ReadForward(FRecord) of
    tsEnd: FEndFlags := EF_END_OF_TAPE;
    tsMark:
      begin
        FStatus := ST_TAPE_MARK;
        FEndFlags := EF_EXCEPTION;
      end;
    tsRecord:
      begin
        Count := Min(int64(length(FRecord)), ByteCount);
        FRecordSize := length(FRecord);
        if FRecordSize > ByteCount then
        begin
          FStatus := ST_LONG_RECORD;
          FEndFlags := EF_EXCEPTION;
        end;
        if Opcode = OP_READ then
        begin
          Enter(phToMemory, Buffer, Count);
          exit;
        end;
        if (Opcode = OP_COMPARE) and (FStatus = 0) then
        begin
          Enter(phCompare, Buffer, Count);
          exit;
        end;
        if Opcode = OP_ACCESS then
          FPacket[PK_COUNT] := Count and $FFFF;
      end;
  end;
  PrepareResponse(Opcode);
  Respond;
end;

{ The bytes of a record have gone to or come from memory. }
procedure TTqk11.DataMoved(Failed: boolean);
var
  Opcode: longint;
begin
  Opcode := FPacket[PK_OPCODE] and $FF;
  if Failed then
  begin
    FStatus := ST_NO_MEMORY;
    FEndFlags := FEndFlags or EF_LOGGED or EF_EXCEPTION;
    if Opcode in [OP_READ, OP_WRITE] then
    begin
      SetLong(FPacket, PK_COUNT, 0);
      FRecordSize := 0;
    end;
  end
  else
    case Opcode of
      OP_READ: SetLong(FPacket, PK_COUNT, FStepCount);
      OP_WRITE:
        begin
          FTape.WriteRecord(FRecord);
          FRecordSize := FStepCount;
          SetLong(FPacket, PK_COUNT, FStepCount);
        end;
      OP_COMPARE:
        if FStatus = ST_COMPARE then
          FPacket[PK_COUNT] := FStepCount and $FFFF;
    end;
  PrepareResponse(Opcode);
  Respond;
end;

{ -- responses ---------------------------------------------------------------------------------------- }

{ The response goes into the packet that the command came in. }
procedure TTqk11.PrepareResponse(Opcode: longint);
begin
  if Opcode in TapeCommands then
  begin
    if FTape <> nil then
      SetLong(FPacket, PK_POSITION, FTape.Position)
    else
      SetLong(FPacket, PK_POSITION, 0);
    SetLong(FPacket, PK_RECORD, FRecordSize);
  end;
  FPacket[PK_LENGTH] := FResponseSize;
  FPacket[PK_CONNECTION] := CONNECTION_TMSCP shl 8 or CREDIT;
  if Opcode = OP_SET_CONTROLLER then
    FPacket[PK_CONNECTION] := CONNECTION_TMSCP shl 8 or FIRST_CREDITS;
  FPacket[PK_OPCODE] := (Opcode or OP_END) and $FF or FEndFlags shl 8;
  FPacket[PK_MODIFIERS] := FStatus;
end;

{ Find out whether the host has room for the response in FPacket. }
procedure TTqk11.Respond;
begin
  Enter(phResponseDescriptor, FResponses.Address + FResponses.Index, 2);
end;

{ -- interrupts ------------------------------------------------------------------------------------------ }

procedure TTqk11.GetRequests(var Requests: TInterruptRequests);
begin
  if FInterrupt and (FVector <> 0) then
    Requests.Add(FVector, LEVEL);
end;

procedure TTqk11.Acknowledge(Vector: longint);
begin
  FInterrupt := false;
end;

{ -- snapshots: transfers in progress are lost, as in the Python version. While a command waits for the
  tape there can be no snapshot at all: see unit Snapshot. --------------------------------------------- }

procedure RingState(Archive: TStateArchive; const Name: string; var Ring: TRing);
var
  Part: TStateArchive;
begin
  Part := Archive.BeginPart(Name);
  Part.Int('ioff', Ring.FlagOffset);
  Part.Long('ba', Ring.Address);
  Part.Long('lnt', Ring.Size);
  Part.Long('idx', Ring.Index);
  Archive.EndPart(Name, Part);
end;

procedure TTqk11.State(Archive: TStateArchive);
var
  Port, At: longint;
begin
  Archive.Int('base', Base);
  Port := ord(FPort);
  Archive.Int('csta', Port);
  FPort := TPortState(Port mod 9);
  Archive.Int('sa', FSa);
  Archive.Int('saw', FWritten);
  Archive.Int('s1dat', FStep1);
  Archive.Long('comm', FComm);
  Archive.Int('prgi', FPurge);
  Archive.Int('vector', FVector);
  RingState(Archive, 'cq', FCommands);
  RingState(Archive, 'rq', FResponses);
  Archive.Bool('int_pending', FInterrupt);
  Archive.Bool('writable', FWritable);
  Archive.Int('drive_model', FModel);
  Archive.RemarkInt('rsp_queue_len', length(FHeldBack));
  Archive.RemarkInt('pending_len', length(FReady));
  At := 0;
  if FTape <> nil then
  begin
    Archive.Remark('tape_path', FTape.Path);
    At := FTape.Position;
  end
  else
    Archive.Remark('tape_path', '');
  Archive.Int('tape_pos', At);
  if Archive.Saving then
    exit;
  if FTape <> nil then
    FTape.Position := At;
  FDelayed := nil;
  FReady := nil;
  FHeldBack := nil;
  FPhase := phIdle;
  DmaRequest := false;
end;

end.
