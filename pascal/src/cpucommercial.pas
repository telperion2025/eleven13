{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ The commercial instruction set of the 11/94, opcodes 076000-076377 (bit 7 is ignored):

      020-027 L2DR     load two string descriptors from the list at Rn into R0-R3
      060-067 L3DR     load three, into R0-R5
      030 MOVC   031 MOVRC   032 MOVTC    move a string (also reversed, translated)
      040 LOCC   041 SKPC                 find, skip a character
      042 SCANC  043 SPANC                find, skip characters of a set
      044 CMPC   045 MATC                 compare strings, count characters of a set
      050-057 ADDN SUBN CMPN CVTNL CVTPN CVTNP ASHN CVTLN     numeric strings
      070-077 ADDP SUBP CMPP CVTPL MULP DIVP ASHP CVTLP       packed strings

  A string descriptor is two words: the length (for a decimal string, the type in
  <14:12> and the number of digits in <4:0>) and the address. The register form has
  the descriptors in R0:R1, R2:R3 and R4:R5, and other arguments in R4 and R5. The
  inline form, with bit 6 set, has the addresses of the descriptors and the other
  arguments in the words after the instruction, and leaves the registers alone.

  An instruction runs to completion; the real ones can be interrupted.

  Counterpart of pdp11/cpu/instructions/cis.py, and faithful to its simplifications:
  after a left shift ASHN and ASHP compute V from the digits that stay. }
unit CpuCommercial;

{$mode objfpc}{$H+}

interface

uses Cpu;

procedure DefineCommercialInstructions(C: TCpu);

implementation

uses Profiles, Bus, CpuState, Decimals;

type
  TDescriptor = record
    Length, Address: longint;
  end;

  { Types of a decimal string, from its descriptor }
  TStringType = (stZoned, stUnsignedZoned, stTrailingOverpunch, stLeadingOverpunch,
    stTrailingSeparate, stLeadingSeparate, stPacked, stUnsignedPacked);

const
  WORD_MASK = &177777;

function StringType(const D: TDescriptor): TStringType; inline;
begin
  Result := TStringType(D.Length shr 12 and 7);
end;

{ Number of digits }
function DigitCount(const D: TDescriptor): longint; inline;
begin
  Result := D.Length and &37;
end;

function WithType(const D: TDescriptor; NewType: TStringType): TDescriptor;
begin
  Result.Length := ord(NewType) shl 12 or DigitCount(D);
  Result.Address := D.Address;
end;

procedure SetCodes(C: TCpu; Negative, Zero, Overflow, Carry: boolean);
begin
  C.State.Psw := (C.State.Psw and not PSW_CC)
    or ord(Negative) shl 3 or ord(Zero) shl 2 or ord(Overflow) shl 1 or ord(Carry);
end;

{ N and Z from the low 16 bits of a result }
procedure SetWordCodes(C: TCpu; Value: longint; Overflow, Carry: boolean);
begin
  Value := Value and WORD_MASK;
  SetCodes(C, Value and &100000 <> 0, Value = 0, Overflow, Carry);
end;

{ -- operands -------------------------------------------------------------------- }

function InlineWord(C: TCpu): longint;
begin
  Result := C.Board.FetchWord(C.State.R[PC]);
  C.State.R[PC] := (C.State.R[PC] + 2) and WORD_MASK;
end;

function IsInline(C: TCpu): boolean; inline;
begin
  Result := C.Op and &100 <> 0;
end;

function ReadDescriptor(C: TCpu; Address: longint): TDescriptor;
begin
  Result.Length := C.Board.ReadWord(Address);
  Result.Address := C.Board.ReadWord((Address + 2) and WORD_MASK);
end;

function RegisterDescriptor(C: TCpu; Reg: longint): TDescriptor;
begin
  Result.Length := C.State.R[Reg];
  Result.Address := C.State.R[Reg + 1];
end;

{ Descriptor operand number Index }
function DescriptorOperand(C: TCpu; Index: longint): TDescriptor;
begin
  if IsInline(C) then
    Result := ReadDescriptor(C, InlineWord(C))
  else
    Result := RegisterDescriptor(C, 2 * Index);
end;

function ReadStringByte(C: TCpu; Address: longint): longint; inline;
begin
  Result := C.Board.ReadByte(Address and WORD_MASK);
end;

procedure WriteStringByte(C: TCpu; Address, Value: longint); inline;
begin
  C.Board.WriteByte(Address and WORD_MASK, Value);
end;

{ -- decimal strings ----------------------------------------------------------------- }

{ An overpunched character stands for a digit and the sign. Returns the digit, plus
  200 for a minus. }
function FromOverpunch(Character: longint): longint;
begin
  case Character of
    ord('0')..ord('9'): Result := Character - ord('0');
    ord('{'): Result := 0;
    ord('}'), ord('!'), ord(':'), ord('m'): Result := &200;
    ord('A')..ord('I'): Result := Character - ord('A') + 1;
    ord('J')..ord('R'): Result := (Character - ord('J') + 1) or &200;
  else
    Result := 0;
  end;
end;

function ToOverpunch(Digit: longint; Negative: boolean): longint;
begin
  if Digit = 0 then
    if Negative then
      Result := ord('}')
    else
      Result := ord('{')
  else if Negative then
    Result := ord('J') + Digit - 1
  else
    Result := ord('A') + Digit - 1;
end;

{ The sign is given separately too, because a string can hold minus zero. }
function ReadDecimal(C: TCpu; const D: TDescriptor; out MinusSign: boolean): TDecimal;
var
  Kind: TStringType;
  n, i, Size, Digit: longint;
  Bytes: array[0..31] of longint;
begin
  Result.Clear;
  MinusSign := false;
  Kind := StringType(D);
  n := DigitCount(D);
  Size := n;
  if Kind in [stPacked, stUnsignedPacked] then
    Size := n div 2 + 1
  else if Kind in [stTrailingSeparate, stLeadingSeparate] then
    Size := n + 1;
  if Size = 0 then
    exit;                                     { an empty string is zero }
  for i := 0 to Size - 1 do
    Bytes[i] := ReadStringByte(C, D.Address + i);
  case Kind of
    stPacked, stUnsignedPacked:
      begin
        for i := 0 to n do
        begin
          Digit := Bytes[i div 2];
          if not odd(i) then
            Digit := Digit shr 4;
          Digit := Digit and 15;
          if i < n then
            Result.AppendDigit(Digit)
          else
            Result.Negative := (Kind = stPacked) and (Digit = &15);
        end;
      end;
    stTrailingSeparate, stLeadingSeparate:
      begin
        if Kind = stLeadingSeparate then
          for i := 1 to n do
            Result.AppendDigit(Bytes[i] - ord('0'))
        else
          for i := 0 to n - 1 do
            Result.AppendDigit(Bytes[i] - ord('0'));
        if Kind = stLeadingSeparate then
          Result.Negative := Bytes[0] = ord('-')
        else
          Result.Negative := Bytes[n] = ord('-');
      end;
    stZoned, stUnsignedZoned:
      begin
        for i := 0 to n - 1 do
          Result.AppendDigit(Bytes[i] and &177 - ord('0'));
        Result.Negative := (Kind = stZoned) and (Bytes[n - 1] and &200 <> 0);
      end;
    stTrailingOverpunch, stLeadingOverpunch:
      for i := 0 to n - 1 do
        if i = (n - 1) * ord(Kind = stTrailingOverpunch) then
        begin
          Digit := FromOverpunch(Bytes[i]);
          Result.AppendDigit(Digit and 15);
          Result.Negative := Digit and &200 <> 0;
        end
        else
          Result.AppendDigit(Bytes[i] - ord('0'));
  end;
  MinusSign := Result.Negative;
  Result.Normalise;
end;

function ReadDecimal(C: TCpu; const D: TDescriptor): TDecimal;
var
  MinusSign: boolean;
begin
  Result := ReadDecimal(C, D, MinusSign);
end;

{ Write the low digits of a number, as many as the string has. }
procedure WriteDecimal(C: TCpu; const D: TDescriptor; const Number: TDecimal; Negative: boolean);
var
  Kind: TStringType;
  n, i, Size, Sign: longint;
  Digits: array[0..32] of longint;             { the highest one first }
  Address: longint;
begin
  Kind := StringType(D);
  n := DigitCount(D);
  for i := 0 to n - 1 do
    if n - 1 - i < Number.Count then
      Digits[i] := Number.Digits[n - 1 - i]
    else
      Digits[i] := 0;
  Address := D.Address;
  case Kind of
    stPacked, stUnsignedPacked:
      begin
        if Kind = stUnsignedPacked then
          Sign := 15
        else
          Sign := 12 + ord(Negative);
        Digits[n] := Sign;
        Digits[n + 1] := 0;
        Size := n div 2 + 1;
        for i := 0 to Size - 1 do
          WriteStringByte(C, Address + i, Digits[2 * i] shl 4 or Digits[2 * i + 1]);
      end;
    stTrailingSeparate, stLeadingSeparate:
      begin
        Sign := ord('+');
        if Negative then
          Sign := ord('-');
        if Kind = stLeadingSeparate then
        begin
          WriteStringByte(C, Address, Sign);
          inc(Address);
        end;
        for i := 0 to n - 1 do
          WriteStringByte(C, Address + i, ord('0') + Digits[i]);
        if Kind = stTrailingSeparate then
          WriteStringByte(C, Address + n, Sign);
      end;
    stZoned, stUnsignedZoned:
      for i := 0 to n - 1 do
        WriteStringByte(C, Address + i, (ord('0') + Digits[i])
          or ord((Kind = stZoned) and Negative and (i = n - 1)) shl 7);
    stTrailingOverpunch, stLeadingOverpunch:
      for i := 0 to n - 1 do
        if i = (n - 1) * ord(Kind = stTrailingOverpunch) then
          WriteStringByte(C, Address + i, ToOverpunch(Digits[i], Negative))
        else
          WriteStringByte(C, Address + i, ord('0') + Digits[i]);
  end;
end;

{ -- decimal arithmetic ------------------------------------------------------------------ }

type
  TArithmetic = (arAdd, arSubtract, arMultiply, arDivide);

procedure Arithmetic(C: TCpu; Operation: TArithmetic);
var
  Descriptors: array[0..2] of TDescriptor;
  A, B, Value: TDecimal;
  i: longint;
  Overflow, Carry: boolean;
begin
  for i := 0 to 2 do
    Descriptors[i] := DescriptorOperand(C, i);
  A := ReadDecimal(C, Descriptors[0]);
  B := ReadDecimal(C, Descriptors[1]);
  if (Operation = arDivide) and B.IsZero then
  begin
    SetCodes(C, false, true, true, true);
    exit;
  end;
  case Operation of
    arAdd: Value := DecimalAdd(A, B);
    arSubtract: Value := DecimalAdd(A, DecimalNegate(B));
    arMultiply: Value := DecimalMultiply(A, B);
    arDivide: Value := DecimalDivide(A, B);
  end;
  Overflow := Value.Count > DigitCount(Descriptors[2]);
  Carry := Overflow;
  if Operation = arSubtract then
    Carry := DecimalCompare(A, B) < 0
  else if Operation = arDivide then
    Carry := false;
  C.State.Psw := (C.State.Psw and not (PSW_V or PSW_C)) or ord(Overflow) shl 1 or ord(Carry);
  WriteDecimal(C, Descriptors[2], Value, Value.Negative);
  SetWordCodes(C, Value.LowBits and WORD_MASK, Overflow, Carry);
end;

procedure AddDecimal(C: TCpu);
begin
  Arithmetic(C, arAdd);
end;

procedure SubtractDecimal(C: TCpu);
begin
  Arithmetic(C, arSubtract);
end;

procedure Mulp(C: TCpu);
begin
  Arithmetic(C, arMultiply);
end;

procedure Divp(C: TCpu);
begin
  Arithmetic(C, arDivide);
end;

procedure CompareDecimal(C: TCpu);
var
  First, Second: TDescriptor;
  A, B: TDecimal;
begin
  First := DescriptorOperand(C, 0);
  Second := DescriptorOperand(C, 1);
  A := ReadDecimal(C, First);
  B := ReadDecimal(C, Second);
  SetWordCodes(C, DecimalAdd(A, DecimalNegate(B)).LowBits and WORD_MASK, false, DecimalCompare(A, B) < 0);
end;

{ ASHN and ASHP. The argument has the count in <6:0>, the direction in <7> (1 is to
  the right) and the rounding digit in <11:8>. }
procedure ShiftDecimal(C: TCpu);
var
  Source, Destination: TDescriptor;
  Argument, Count: longint;
  Number: TDecimal;
  Lost, WasNegative: boolean;
begin
  Source := DescriptorOperand(C, 0);
  Destination := DescriptorOperand(C, 1);
  if IsInline(C) then
    Argument := InlineWord(C)
  else
    Argument := C.State.R[4];
  Count := Argument and &177;
  Number := ReadDecimal(C, Source);
  WasNegative := Number.Negative;
  if Argument and &200 = 0 then
  begin
    Lost := Number.HasLowDigits(Count);
    Number.ShiftLeft(Count);
    C.State.Psw := (C.State.Psw and not (PSW_V or PSW_C)) or ord(Lost) shl 1;
  end
  else
  begin
    Number.ShiftRight(Count, Argument shr 8 and 15 >= 5, Lost);
    Number.Negative := WasNegative and not Number.IsZero;
    C.State.Psw := (C.State.Psw and not (PSW_V or PSW_C)) or ord(Lost);
  end;
  WriteDecimal(C, Destination, Number, Number.Negative);
  C.State.Psw := C.State.Psw and not (PSW_N or PSW_Z)
    or longint(Number.LowBits) shr 12 and PSW_N
    or ord(Number.LowBits and WORD_MASK = 0) shl 2;
end;

{ -- conversions --------------------------------------------------------------------------- }

{ The conversions read and write packed strings as packed whatever their type says,
  and take a packed type for a numeric string to mean unsigned zoned. }
function AsPacked(const D: TDescriptor): TDescriptor;
begin
  if StringType(D) = stUnsignedPacked then
    Result := WithType(D, stUnsignedPacked)
  else
    Result := WithType(D, stPacked);
end;

function AsNumeric(const D: TDescriptor): TDescriptor;
begin
  Result := D;
  if StringType(D) in [stPacked, stUnsignedPacked] then
    Result := WithType(D, stUnsignedZoned);
end;

{ Condition codes for a string that has been written }
procedure SetStringCodes(C: TCpu; const D: TDescriptor; const Number: TDecimal; Negative: boolean);
var
  Zero: boolean;
begin
  Zero := not Number.HasLowDigits(DigitCount(D));
  SetCodes(C,
    Negative and not Zero and not (StringType(D) in [stUnsignedZoned, stUnsignedPacked]),
    Zero, Number.Count > DigitCount(D), false);
end;

{ CVTNL, CVTPL: decimal string to 32-bit integer }
procedure ToLong(C: TCpu; Source: TDescriptor);
var
  Destination: longint;
  Number: TDecimal;
  Value: int64;
  Bits: longword;
  Fits, MinusSign: boolean;
begin
  Destination := -1;
  if IsInline(C) then
    Destination := InlineWord(C);
  Number := ReadDecimal(C, Source, MinusSign);
  Value := Number.AsInt64(Fits);
  Bits := Number.LowBits;
  SetCodes(C, Bits and $80000000 <> 0, Bits = 0,
    not Fits or (Value > high(longint)) or (Value < low(longint)),
    MinusSign and (Bits <> 0));
  if Destination >= 0 then
  begin
    C.Board.WriteWord(Destination, Bits and WORD_MASK);
    C.Board.WriteWord((Destination + 2) and WORD_MASK, Bits shr 16);
    exit;
  end;
  C.State.R[0] := 0;
  C.State.R[1] := 0;
  C.State.R[2] := Bits shr 16;
  C.State.R[3] := Bits and WORD_MASK;
end;

procedure Cvtnl(C: TCpu);
begin
  ToLong(C, AsNumeric(DescriptorOperand(C, 0)));
end;

procedure Cvtpl(C: TCpu);
begin
  ToLong(C, WithType(DescriptorOperand(C, 0), stPacked));
end;

{ CVTPN, CVTNP: packed to numeric string and back }
procedure ConvertString(C: TCpu; ToPacked: boolean);
var
  Source, Destination: TDescriptor;
  Number: TDecimal;
  MinusSign: boolean;
begin
  Source := DescriptorOperand(C, 0);
  Destination := DescriptorOperand(C, 1);
  if ToPacked then
  begin
    Number := ReadDecimal(C, AsNumeric(Source), MinusSign);
    WriteDecimal(C, AsPacked(Destination), Number, MinusSign);
  end
  else
  begin
    Number := ReadDecimal(C, WithType(Source, stPacked), MinusSign);
    WriteDecimal(C, AsNumeric(Destination), Number, MinusSign);
  end;
  SetStringCodes(C, Destination, Number, MinusSign);
  if IsInline(C) then
    exit;
  C.State.R[0] := 0;
  C.State.R[1] := 0;
end;

procedure Cvtpn(C: TCpu);
begin
  ConvertString(C, false);
end;

procedure Cvtnp(C: TCpu);
begin
  ConvertString(C, true);
end;

{ CVTLN, CVTLP: 32-bit integer to decimal string. In registers the high word is in
  R2; in memory the low word comes first. }
procedure FromLong(C: TCpu; ToPacked: boolean);
var
  Destination: TDescriptor;
  Address: longint;
  Value: longword;
  Number: TDecimal;
  Negative: boolean;
begin
  Destination := DescriptorOperand(C, 0);
  if IsInline(C) then
  begin
    Address := InlineWord(C);
    Value := C.Board.ReadWord(Address);
    Value := Value or longword(C.Board.ReadWord((Address + 2) and WORD_MASK)) shl 16;
  end
  else
  begin
    Value := longword(C.State.R[2]) shl 16 or longword(C.State.R[3]);
    C.State.R[2] := 0;
    C.State.R[3] := 0;
  end;
  Negative := Value and $80000000 <> 0;
  if Negative then
    Value := not Value + 1;
  Number.SetFrom(Value);
  if ToPacked then
    WriteDecimal(C, AsPacked(Destination), Number, Negative)
  else
    WriteDecimal(C, AsNumeric(Destination), Number, Negative);
  SetStringCodes(C, Destination, Number, Negative);
end;

procedure Cvtln(C: TCpu);
begin
  FromLong(C, false);
end;

procedure Cvtlp(C: TCpu);
begin
  FromLong(C, true);
end;

{ -- character strings ------------------------------------------------------------------------- }

{ L2DR, L3DR: Rn points to a list of descriptor addresses. }
procedure LoadDescriptors(C: TCpu; Count: longint);
var
  Reg, List, Address, i: longint;
begin
  Reg := C.Op and 7;
  List := C.State.R[Reg];
  for i := 0 to Count - 1 do
  begin
    Address := C.Board.ReadWord((List + 2 * i) and WORD_MASK, Reg = PC);
    C.State.R[2 * i] := C.Board.ReadWord(Address);
    C.State.R[2 * i + 1] := C.Board.ReadWord((Address + 2) and WORD_MASK);
  end;
  if Reg >= 2 * Count then
    C.State.R[Reg] := (C.State.R[Reg] + 2 * Count) and WORD_MASK;
end;

procedure L2dr(C: TCpu);
begin
  LoadDescriptors(C, 2);
end;

procedure L3dr(C: TCpu);
begin
  LoadDescriptors(C, 3);
end;

type
  TMoveKind = (mvPlain, mvReversed, mvTranslated);

{ Move one character, translated if there is a table. }
procedure MoveCharacter(C: TCpu; Source, Destination, Table: longint);
var
  Character: longint;
begin
  Character := ReadStringByte(C, Source);
  if Table >= 0 then
    Character := ReadStringByte(C, Table + Character);
  WriteStringByte(C, Destination, Character);
end;

{ Move as many characters as both strings have, and pad the rest of the destination
  with the fill character. MOVRC puts the string at the end of the destination. When
  the source starts below the destination, the move goes from the end to the start,
  so that they can overlap. Condition codes are those of comparing the lengths. }
procedure MoveString(C: TCpu; Kind: TMoveKind);
var
  Source, Destination: TDescriptor;
  SourceAddress, DestinationAddress, Fill, Table, Moved, FillStart, i: longint;
begin
  Table := -1;
  if IsInline(C) then
  begin
    SourceAddress := InlineWord(C);
    DestinationAddress := InlineWord(C);
    Fill := InlineWord(C) and &377;
    Source := ReadDescriptor(C, SourceAddress);
    Destination := ReadDescriptor(C, DestinationAddress);
    if Kind = mvTranslated then
      Table := InlineWord(C);
  end
  else
  begin
    Source := RegisterDescriptor(C, 0);
    Destination := RegisterDescriptor(C, 2);
    Fill := C.State.R[4] and &377;
    if Kind = mvTranslated then
      Table := C.State.R[5];
  end;
  Moved := Source.Length;
  if Destination.Length < Moved then
    Moved := Destination.Length;
  FillStart := Destination.Address + Moved;
  if Kind = mvReversed then
  begin
    for i := 0 to Moved - 1 do
      MoveCharacter(C, Source.Address + i, Destination.Address + Destination.Length - 1 - i, Table);
    FillStart := Destination.Address;
  end
  else if Source.Address < Destination.Address then
    for i := Moved - 1 downto 0 do
      MoveCharacter(C, Source.Address + i, Destination.Address + i, Table)
  else
    for i := 0 to Moved - 1 do
      MoveCharacter(C, Source.Address + i, Destination.Address + i, Table);
  for i := 0 to Destination.Length - Moved - 1 do
    WriteStringByte(C, FillStart + i, Fill);
  SetWordCodes(C, Source.Length - Destination.Length, false, Source.Length < Destination.Length);
  if IsInline(C) then
    exit;
  C.State.R[0] := Source.Length - Moved;
  for i := 1 to 3 do
    C.State.R[i] := 0;
end;

procedure Movc(C: TCpu);
begin
  MoveString(C, mvPlain);
end;

procedure Movrc(C: TCpu);
begin
  MoveString(C, mvReversed);
end;

procedure Movtc(C: TCpu);
begin
  MoveString(C, mvTranslated);
end;

{ What is left of the string goes to R0:R1, in the inline form too. }
procedure FinishScan(C: TCpu; const Left: TDescriptor);
begin
  C.State.R[0] := Left.Length;
  C.State.R[1] := Left.Address;
  SetWordCodes(C, Left.Length, false, false);
end;

{ LOCC stops at the character, SKPC at anything else. }
procedure Locc(C: TCpu);
var
  Text: TDescriptor;
  Address, Wanted: longint;
begin
  if IsInline(C) then
  begin
    Address := InlineWord(C);
    Wanted := InlineWord(C) and &377;
    Text := ReadDescriptor(C, Address);
  end
  else
  begin
    Text := RegisterDescriptor(C, 0);
    Wanted := C.State.R[4] and &377;
  end;
  while Text.Length <> 0 do
  begin
    if (ReadStringByte(C, Text.Address) = Wanted) <> odd(C.Op) then
      break;
    dec(Text.Length);
    Text.Address := (Text.Address + 1) and WORD_MASK;
  end;
  FinishScan(C, Text);
end;

{ The operands of SCANC, SPANC and MATC: a table with a byte for each character, and
  a mask that selects a set of them }
procedure SetOperands(C: TCpu; out Text: TDescriptor; out Mask, Table: longint);
var
  Address: longint;
begin
  if IsInline(C) then
  begin
    Address := InlineWord(C);
    Mask := InlineWord(C) and &377;
    Table := InlineWord(C);
    Text := ReadDescriptor(C, Address);
  end
  else
  begin
    Text := RegisterDescriptor(C, 0);
    Mask := C.State.R[4] and &377;
    Table := C.State.R[5];
  end;
end;

{ SCANC stops at a character of the set, SPANC at any other. }
procedure Scanc(C: TCpu);
var
  Text: TDescriptor;
  Mask, Table: longint;
begin
  SetOperands(C, Text, Mask, Table);
  while Text.Length <> 0 do
  begin
    if (ReadStringByte(C, Table + ReadStringByte(C, Text.Address)) and Mask <> 0)
      <> odd(C.Op) then
      break;
    dec(Text.Length);
    Text.Address := (Text.Address + 1) and WORD_MASK;
  end;
  FinishScan(C, Text);
end;

{ Count the characters that are in the set. }
procedure Matc(C: TCpu);
var
  Text: TDescriptor;
  Mask, Table, Count, i: longint;
begin
  SetOperands(C, Text, Mask, Table);
  Count := 0;
  for i := 1 to Text.Length do
  begin
    if ReadStringByte(C, Table + ReadStringByte(C, Text.Address)) and Mask <> 0 then
      inc(Count);
    Text.Address := (Text.Address + 1) and WORD_MASK;
  end;
  Text.Length := Count;
  FinishScan(C, Text);
end;

{ The shorter string counts as padded with the fill character. Condition codes come
  from the first difference. }
procedure Cmpc(C: TCpu);
var
  First, Second: TDescriptor;
  FirstAddress, SecondAddress, Fill, A, B: longint;

  procedure Advance(var D: TDescriptor);
  begin
    if D.Length = 0 then
      exit;
    dec(D.Length);
    D.Address := (D.Address + 1) and WORD_MASK;
  end;

begin
  if IsInline(C) then
  begin
    FirstAddress := InlineWord(C);
    SecondAddress := InlineWord(C);
    Fill := InlineWord(C) and &377;
    First := ReadDescriptor(C, FirstAddress);
    Second := ReadDescriptor(C, SecondAddress);
  end
  else
  begin
    First := RegisterDescriptor(C, 0);
    Second := RegisterDescriptor(C, 2);
    Fill := C.State.R[4] and &377;
  end;
  while (First.Length <> 0) or (Second.Length <> 0) do
  begin
    A := Fill;
    B := Fill;
    if First.Length <> 0 then
      A := ReadStringByte(C, First.Address);
    if Second.Length <> 0 then
      B := ReadStringByte(C, Second.Address);
    if A <> B then
    begin
      SetCodes(C, (A - B) and &200 <> 0, false, false, A < B);
      exit;
    end;
    Advance(First);
    Advance(Second);
  end;
  SetCodes(C, false, true, false, false);
end;

procedure DefineCommercialInstructions(C: TCpu);

  procedure DefineBoth(Code: longint; Handler: TInstruction);
  begin
    C.Define(&076000 or Code, &177477, capCis, Handler);
  end;

var
  i: longint;
begin
  for i := 0 to 7 do
  begin
    DefineBoth(&20 + i, @L2dr);
    DefineBoth(&60 + i, @L3dr);
  end;
  DefineBoth(&30, @Movc);
  DefineBoth(&31, @Movrc);
  DefineBoth(&32, @Movtc);
  DefineBoth(&40, @Locc);
  DefineBoth(&41, @Locc);
  DefineBoth(&42, @Scanc);
  DefineBoth(&43, @Scanc);
  DefineBoth(&44, @Cmpc);
  DefineBoth(&45, @Matc);
  DefineBoth(&50, @AddDecimal);
  DefineBoth(&51, @SubtractDecimal);
  DefineBoth(&52, @CompareDecimal);
  DefineBoth(&53, @Cvtnl);
  DefineBoth(&54, @Cvtpn);
  DefineBoth(&55, @Cvtnp);
  DefineBoth(&56, @ShiftDecimal);
  DefineBoth(&57, @Cvtln);
  DefineBoth(&70, @AddDecimal);
  DefineBoth(&71, @SubtractDecimal);
  DefineBoth(&72, @CompareDecimal);
  DefineBoth(&73, @Cvtpl);
  DefineBoth(&74, @Mulp);
  DefineBoth(&75, @Divp);
  DefineBoth(&76, @ShiftDecimal);
  DefineBoth(&77, @Cvtlp);
end;

end.
