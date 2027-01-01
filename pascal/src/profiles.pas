{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ Machine profiles: the single source of truth for the differences between the
  PDP-11/03, 11/20, 11/70 and 11/94. Nothing else in the emulator asks which
  machine it is running on; it looks at these fields.

  Counterpart of pdp11/config/profiles.py. }
unit Profiles;

{$mode objfpc}{$H+}

interface

type
  { Instruction-set options }
  TCpuCap = (
    capBase,   { every machine }
    capEis,    { MUL, DIV, ASH, ASHC, XOR, SOB, SXT, MARK, RTT }
    capCis,    { commercial instruction set }
    capFpu,    { FP11 floating point }
    capMmu,    { SPL, MFPI, MTPI, MFPD, MTPD }
    capMps);   { MTPS, MFPS }
  TCpuCaps = set of TCpuCap;

  TBusType = (busUnibus, busQbus);

  { What a word access to an odd address does }
  TBusErrorModel = (
    bemUnibusTimeout,   { trap through 4 (11/20, 11/70) }
    bemLsi11Tolerant,   { address bit 0 is ignored (11/03) }
    bemDcj11Strict);    { trap through 4 (11/94) }

  { What the CPU checks when the kernel stack grows down }
  TStackLimitModel = (
    slNone,             { 11/03 }
    slFixed,            { trap below 400 (11/20, 11/94) }
    slRegister);        { stack limit register, with a red zone (11/70) }

  TMachineProfile = record
    Key: string;                     { name on the command line }
    CpuName: string;
    Caps: TCpuCaps;
    Bus: TBusType;
    HasMmu: boolean;
    HasFis: boolean;                 { floating instruction set, 075xxx }
    PhysicalBits: longint;
    MaxRamWords: longint;
    BusErrorModel: TBusErrorModel;
    PowerOnPc: longint;
    DefaultDevices: string;          { separated by spaces, in backplane order }
    LateRegisterSource: boolean;     { a source register is read after the destination's side effects }
    PswMask: longint;                { implemented PSW bits }
    StackLimit: TStackLimitModel;
    HasRtt: boolean;                 { RTT fitted, and RTI traces at once }
    HasSwitchRegister: boolean;      { switches and lights at 177570 }
    PswWriteSetsT: boolean;          { a write to 177776 can change the T bit }
    JumpUsesIncremented: boolean;    { JMP (R)+ goes to R after the increment }
    SwabClearsV: boolean;
    RegisterJumpVector: longint;     { trap for a JMP or JSR to a register }
    CpuType: longint;                { MFPT result; 0: MFPT is reserved }
  end;

const
  MachineProfiles: array[0..3] of TMachineProfile = (
    (Key: '11/03'; CpuName: 'KD11-F (LSI-11)';
     Caps: [capBase, capEis, capMps];
     Bus: busQbus; HasMmu: false; HasFis: true;
     PhysicalBits: 18; MaxRamWords: &100000;
     BusErrorModel: bemLsi11Tolerant; PowerOnPc: &173000;
     DefaultDevices: 'dl11_console kw11l dz11 rx11 rk11_rk05';
     LateRegisterSource: false; PswMask: &377; StackLimit: slNone;
     HasRtt: true; HasSwitchRegister: false; PswWriteSetsT: false;
     JumpUsesIncremented: false; SwabClearsV: true;
     RegisterJumpVector: &4; CpuType: 0),

    (Key: '11/20'; CpuName: 'KD11-B';
     Caps: [capBase];
     Bus: busUnibus; HasMmu: false; HasFis: false;
     PhysicalBits: 16; MaxRamWords: &70000;
     BusErrorModel: bemUnibusTimeout; PowerOnPc: 0;
     DefaultDevices: 'dl11_console kw11l pc11';
     LateRegisterSource: true; PswMask: &377; StackLimit: slFixed;
     HasRtt: false; HasSwitchRegister: true; PswWriteSetsT: true;
     JumpUsesIncremented: true; SwabClearsV: false;
     RegisterJumpVector: &4; CpuType: 0),

    (Key: '11/70'; CpuName: 'KD11-Z';
     Caps: [capBase, capEis, capFpu, capMmu];
     Bus: busUnibus; HasMmu: true; HasFis: false;
     PhysicalBits: 22; MaxRamWords: &10000000;
     BusErrorModel: bemUnibusTimeout; PowerOnPc: &173000;
     DefaultDevices: 'dl11_console kw11l rh70_rp tm11';
     LateRegisterSource: false; PswMask: &174377; StackLimit: slRegister;
     HasRtt: true; HasSwitchRegister: true; PswWriteSetsT: false;
     JumpUsesIncremented: false; SwabClearsV: true;
     RegisterJumpVector: &10; CpuType: 0),

    (Key: '11/94'; CpuName: 'DCJ-11 (J-11)';
     Caps: [capBase, capEis, capCis, capFpu, capMmu, capMps];
     Bus: busQbus; HasMmu: true; HasFis: false;
     PhysicalBits: 22; MaxRamWords: &10000000;
     BusErrorModel: bemDcj11Strict; PowerOnPc: &173000;
     DefaultDevices: 'dl11_console kw11l rk11_rk05 tqk11';
     LateRegisterSource: true; PswMask: &174777; StackLimit: slFixed;
     HasRtt: true; HasSwitchRegister: false; PswWriteSetsT: false;
     JumpUsesIncremented: false; SwabClearsV: true;
     RegisterJumpVector: &10; CpuType: 5));

{ Index into MachineProfiles, or -1. }
function FindProfile(const Key: string): integer;

implementation

function FindProfile(const Key: string): integer;
begin
  for Result := low(MachineProfiles) to high(MachineProfiles) do
    if MachineProfiles[Result].Key = Key then
      exit;
  Result := -1;
end;

end.
