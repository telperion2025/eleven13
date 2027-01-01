{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ --boot: what a DEC boot PROM does. Read the first block of a disk or tape into memory
  at 0 and jump to it, with the unit number in R0 and the controller's address in R1.

  Counterpart of pdp11/control/boot.py. }
unit BootLoader;

{$mode objfpc}{$H+}

interface

uses Board;

{ Device: rx, rk, rl, rp, mt or mm }
procedure BootFrom(Board: TSystemBoard; const Device: string);

implementation

uses SysUtils, Bus, CpuState, DiskImages, EmuErrors, Rx11, Rk11, Rl11, Rh70Disk, Rh70Tape, Tm11;

const
  BOOT_STACK = &2000;
  BOOT_BYTES = 512;

procedure ReadDisk(Image: TDiskImage; First, Count: longint; var Data: TBytes);
var
  i: longint;
begin
  if Image = nil then
    exit;
  for i := First to First + Count - 1 do
    Insert(Image.ReadSector(i), Data, length(Data));
end;

{ DEC's tapes start with a label. The boot block is the second record. }
procedure ReadTape(Tape: TTapeImage; const Device: string; var Data: TBytes);
begin
  if Tape = nil then
    exit;
  Tape.Rewind;
  Tape.ReadForward(Data);
  if Tape.ReadForward(Data) <> tsRecord then
    raise EUserError.CreateFmt('--boot %s: %s has no boot block', [Device, Tape.Path]);
  Data := copy(Data, 0, BOOT_BYTES);
end;

procedure BootFrom(Board: TSystemBoard; const Device: string);
var
  Data: TBytes;
  Csr, i: longint;
  Item: TBusDevice;
begin
  Data := nil;
  Csr := 0;
  for i := 0 to Board.Backplane.Count - 1 do
  begin
    Item := Board.Backplane[i];
    Csr := Item.Base;
    if (Device = 'rx') and (Item is TRx11) then
      ReadDisk(TRx11(Item).BootImage, RX01_SECTORS_PER_TRACK, 1, Data)
    else if (Device = 'rk') and (Item is TRk11) then
    begin
      ReadDisk(TRk11(Item).BootImage, 0, 1, Data);
      inc(Csr, &12);                         { the PROM leaves the address of RKDA }
    end
    else if (Device = 'rl') and (Item is TRl11) then
      ReadDisk(TRl11(Item).BootImage, 0, 2, Data)
    else if (Device = 'rp') and (Item is TRh70) then
      ReadDisk(TRh70(Item).BootImage, 0, 1, Data)
    else if (Device = 'mt') and (Item is TTm11) then
    begin
      ReadTape(TTm11(Item).Tape, Device, Data);
      inc(Csr, 2);
    end
    else if (Device = 'mm') and (Item is TTu45) then
      ReadTape(TTu45(Item).BootTape, Device, Data);
    if Data <> nil then
      break;
  end;
  if Data = nil then
    if (Device = 'mt') or (Device = 'mm') then
      raise EUserError.CreateFmt('--boot %s: there is no tape', [Device])
    else
      raise EUserError.CreateFmt('--boot %s: there is no disk', [Device]);
  for i := 0 to length(Data) div 2 - 1 do
    if i <= high(Board.Ram) then
      Board.Ram[i] := Data[2 * i] or Data[2 * i + 1] shl 8;
  Board.State.R[0] := 0;
  Board.State.R[1] := Csr;
  Board.State.R[SP] := BOOT_STACK;
  Board.State.R[PC] := 0;
  Board.State.LoadPsw(0);
end;

end.
