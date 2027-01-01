{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ All the instructions. Which ones a machine has is in its profile. }
unit InstructionSet;

{$mode objfpc}{$H+}

interface

uses Cpu;

procedure DefineInstructions(C: TCpu);

implementation

uses CpuBase, CpuEis, CpuFloat, CpuCommercial;

procedure DefineInstructions(C: TCpu);
begin
  DefineBaseInstructions(C);
  DefineEisInstructions(C);
  DefineFloatInstructions(C);
  DefineCommercialInstructions(C);
end;

end.
