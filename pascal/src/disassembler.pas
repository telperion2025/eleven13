{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ PDP-11 machine code to assembler text, for single steps in the debugger. It covers the
  basic and extended instructions; floating-point and commercial ones appear as numbers.

  Counterpart of disassemble() in pdp11/control/debugger.py. }
unit Disassembler;

{$mode objfpc}{$H+}

interface

uses Board;

{ The instruction at Address in I space. '???': not all of it can be read. }
function Disassemble(Board: TSystemBoard; Address: longint): string;

implementation

uses SysUtils, Bus;

const
  RegisterNames: array[0..7] of string = ('R0', 'R1', 'R2', 'R3', 'R4', 'R5', 'SP', 'PC');

  { By opcode bits <10:8>, below and above 100000 }
  LowBranches: array[1..7] of string = ('BR', 'BNE', 'BEQ', 'BGE', 'BLT', 'BGT', 'BLE');
  HighBranches: array[0..7] of string = ('BPL', 'BMI', 'BHI', 'BLOS', 'BVC', 'BVS', 'BCC', 'BCS');

  { By opcode bits <11:6>, from 50 }
  WordInstructions: array[&50..&67] of string = ('CLR', 'COM', 'INC', 'DEC', 'NEG', 'ADC', 'SBC',
    'TST', 'ROR', 'ROL', 'ASR', 'ASL', 'MARK', 'MFPI', 'MTPI', 'SXT');
  ByteInstructions: array[&50..&67] of string = ('CLRB', 'COMB', 'INCB', 'DECB', 'NEGB', 'ADCB',
    'SBCB', 'TSTB', 'RORB', 'ROLB', 'ASRB', 'ASLB', 'MTPS', 'MFPD', 'MTPD', 'MFPS');

  DoubleOperand: array[1..6] of string = ('MOV', 'CMP', 'BIT', 'BIC', 'BIS', 'ADD');
  Extended: array[0..4] of string = ('MUL', 'DIV', 'ASH', 'ASHC', 'XOR');

function Octal(Value: longint): string;
begin
  Result := OctStr(Value and &177777, 6);
end;

function ConditionCodes(Op: longint): string;
begin
  if Op and &17 = 0 then
    exit('NOP');
  Result := 'CL';
  if Op and &20 <> 0 then
    Result := 'SE';
  case Op and &17 of
    1: Result := Result + 'C';
    2: Result := Result + 'V';
    4: Result := Result + 'Z';
    8: Result := Result + 'N';
    15:
      if Op and &20 <> 0 then
        Result := 'SCC'
      else
        Result := 'CCC';
  else
    Result := Result + ' ' + OctStr(Op and &17, 2);
  end;
end;

function Decode(Board: TSystemBoard; Address: longint): string;
var
  Op, Next: longint;

  function NextWord: longint;
  begin
    Result := Board.ExamineWord(Next, true);
    Next := (Next + 2) and &177777;
  end;

  function Operand(Spec: longint): string;
  var
    Reg, Value: longint;
  begin
    Reg := Spec and 7;
    Result := RegisterNames[Reg];
    case Spec shr 3 and 7 of
      1: Result := '(' + Result + ')';
      2, 3:
        begin
          if Reg = 7 then
            Result := '#' + Octal(NextWord)
          else
            Result := '(' + Result + ')+';
          if Spec and &10 <> 0 then
            Result := '@' + Result;
        end;
      4: Result := '-(' + Result + ')';
      5: Result := '@-(' + Result + ')';
      6, 7:
        begin
          Value := NextWord;
          if Reg = 7 then
            Result := Octal(Value + Next)
          else
            Result := Octal(Value) + '(' + Result + ')';
          if Spec and &10 <> 0 then
            Result := '@' + Result;
        end;
    end;
  end;

  function Branch(const Name: string): string;
  begin
    Result := Name + ' ' + Octal(Next + 2 * shortint(Op and &377));
  end;

begin
  Next := Address;
  Op := NextWord;
  Result := '';
  case Op of
    0: exit('HALT');
    1: exit('WAIT');
    2: exit('RTI');
    3: exit('BPT');
    4: exit('IOT');
    5: exit('RESET');
    6: exit('RTT');
    7: exit('MFPT');
    &100..&177: exit('JMP ' + Operand(Op));
    &200..&207: exit('RTS ' + RegisterNames[Op and 7]);
    &230..&237: exit('SPL ' + chr(ord('0') + Op and 7));
    &240..&277: exit(ConditionCodes(Op));
    &300..&377: exit('SWAB ' + Operand(Op));
    &400..&3777: exit(Branch(LowBranches[Op shr 8]));
    &4000..&4777: exit('JSR ' + RegisterNames[Op shr 6 and 7] + ',' + Operand(Op));
    &5000..&6777:
      if Op shr 6 = &64 then
        exit('MARK ' + OctStr(Op and &77, 2))
      else
        exit(WordInstructions[Op shr 6] + ' ' + Operand(Op));
    &100000..&103777: exit(Branch(HighBranches[Op shr 8 and 7]));
    &104000..&104377: exit('EMT ' + OctStr(Op and &377, 3));
    &104400..&104777: exit('TRAP ' + OctStr(Op and &377, 3));
    &105000..&106777: exit(ByteInstructions[Op shr 6 and &77] + ' ' + Operand(Op));
    &070000..&073777:
      exit(Extended[Op shr 9 and 7] + ' ' + Operand(Op) + ',' + RegisterNames[Op shr 6 and 7]);
    &074000..&074777: exit('XOR ' + RegisterNames[Op shr 6 and 7] + ',' + Operand(Op));
    &075000..&075037:
      case Op shr 3 and 3 of
        0: exit('FADD ' + RegisterNames[Op and 7]);
        1: exit('FSUB ' + RegisterNames[Op and 7]);
        2: exit('FMUL ' + RegisterNames[Op and 7]);
        3: exit('FDIV ' + RegisterNames[Op and 7]);
      end;
    &077000..&077777:
      exit('SOB ' + RegisterNames[Op shr 6 and 7] + ',' + Octal(Next - 2 * (Op and &77)));
    &076000..&076777: exit('CIS ' + Octal(Op));
    &170000..&177777: exit('FP ' + Octal(Op));
  end;
  if (Op shr 12 and 7 in [1..6]) then
  begin
    Result := DoubleOperand[Op shr 12 and 7];
    if Op and &170000 = &160000 then
      Result := 'SUB'
    else if Op and &100000 <> 0 then
      Result := Result + 'B';
    Result := Result + ' ' + Operand(Op shr 6 and &77);
    Result := Result + ',' + Operand(Op);
  end
  else
    Result := Octal(Op) + ' (reserved)';
end;

function Disassemble(Board: TSystemBoard; Address: longint): string;
begin
  try
    Result := Decode(Board, Address);
  except
    on EBusAbort do
      Result := '???';
  end;
end;

end.
