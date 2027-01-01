{ Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE. }
{ Whole decimal numbers of up to 256 digits, for the commercial instructions: they
  work on strings of up to 31 digits, and a shift can add 127 more. }
unit Decimals;

{$mode objfpc}{$H+}{$modeswitch advancedrecords}

interface

const
  MAX_DIGITS = 256;

type
  TDecimal = record
  private
    procedure Trim;
  public
    Negative: boolean;                          { never set for zero }
    Count: longint;                             { digits, without leading zeros }
    Digits: array[0..MAX_DIGITS - 1] of longint;     { the lowest one first }
    procedure Clear;
    { Multiply by ten and add. The digit can be out of range, as it is when a
      program has something else than digits in a decimal string; Normalise puts
      that right after the last one. }
    procedure AppendDigit(Digit: longint);
    procedure Normalise;
    procedure SetFrom(Value: longword);
    function IsZero: boolean;
    { Some digit below position N is not zero. }
    function HasLowDigits(N: longint): boolean;
    { Multiply by 10**N. }
    procedure ShiftLeft(N: longint);
    { Divide by 10**N, and round up when the first digit lost is 5 or more. }
    procedure ShiftRight(N: longint; RoundUp: boolean; out Lost: boolean);
    { The low 32 bits, in two's complement }
    function LowBits: longword;
    { The number itself, when it fits in 18 digits }
    function AsInt64(out Fits: boolean): int64;
  end;

function DecimalAdd(const A, B: TDecimal): TDecimal;
function DecimalNegate(const A: TDecimal): TDecimal;
function DecimalMultiply(const A, B: TDecimal): TDecimal;
{ Rounds toward zero. B is not zero. }
function DecimalDivide(const A, B: TDecimal): TDecimal;
{ -1, 0 or 1 }
function DecimalCompare(const A, B: TDecimal): longint;

implementation

procedure TDecimal.Trim;
begin
  while (Count > 0) and (Digits[Count - 1] = 0) do
    dec(Count);
  if Count = 0 then
    Negative := false;
end;

procedure TDecimal.Clear;
begin
  FillChar(self, sizeof(self), 0);
end;

procedure TDecimal.AppendDigit(Digit: longint);
begin
  Move(Digits[0], Digits[1], Count * sizeof(longint));
  Digits[0] := Digit;
  inc(Count);
end;

procedure TDecimal.Normalise;
var
  i, Value, Carry, Pass: longint;
begin
  for Pass := 1 to 2 do
  begin
    Carry := 0;
    i := 0;
    while (i < Count) or (Carry > 0) do
    begin
      if i = Count then
      begin
        Digits[i] := 0;
        inc(Count);
      end;
      Value := Digits[i] + Carry;
      Carry := Value div 10;
      Value := Value mod 10;
      if Value < 0 then
      begin
        inc(Value, 10);
        dec(Carry);
      end;
      Digits[i] := Value;
      inc(i);
    end;
    if Carry = 0 then
      break;
    { Below zero: take the opposite, and carry again. }
    for i := 0 to Count - 1 do
      Digits[i] := -Digits[i];
    Digits[Count] := -Carry;
    inc(Count);
    Negative := not Negative;
  end;
  Trim;
end;

procedure TDecimal.SetFrom(Value: longword);
begin
  Clear;
  while Value <> 0 do
  begin
    Digits[Count] := Value mod 10;
    Value := Value div 10;
    inc(Count);
  end;
end;

function TDecimal.IsZero: boolean;
begin
  Result := Count = 0;
end;

function TDecimal.HasLowDigits(N: longint): boolean;
var
  i: longint;
begin
  Result := false;
  for i := 0 to N - 1 do
    if (i < Count) and (Digits[i] <> 0) then
      exit(true);
end;

procedure TDecimal.ShiftLeft(N: longint);
begin
  if (Count = 0) or (N = 0) then
    exit;
  Move(Digits[0], Digits[N], Count * sizeof(longint));
  FillChar(Digits[0], N * sizeof(longint), 0);
  inc(Count, N);
end;

procedure TDecimal.ShiftRight(N: longint; RoundUp: boolean; out Lost: boolean);
begin
  Lost := HasLowDigits(N);
  RoundUp := RoundUp and (N > 0) and (N <= Count) and (Digits[N - 1] >= 5);
  if N >= Count then
    Count := 0
  else
  begin
    dec(Count, N);
    Move(Digits[N], Digits[0], Count * sizeof(longint));
  end;
  if RoundUp then
  begin
    if Count = 0 then
    begin
      Digits[0] := 0;
      Count := 1;
    end;
    inc(Digits[0]);
    Normalise;
  end;
  Trim;
end;

function TDecimal.LowBits: longword;
var
  i: longint;
  Sum: qword;
begin
  Sum := 0;
  for i := Count - 1 downto 0 do
    Sum := (Sum * 10 + Digits[i]) and $FFFFFFFF;
  if Negative then
    Sum := ($100000000 - Sum) and $FFFFFFFF;
  Result := Sum;
end;

function TDecimal.AsInt64(out Fits: boolean): int64;
var
  i: longint;
begin
  Result := 0;
  Fits := Count <= 18;
  if not Fits then
    exit;
  for i := Count - 1 downto 0 do
    Result := Result * 10 + Digits[i];
  if Negative then
    Result := -Result;
end;

{ Compares without the signs }
function CompareMagnitude(const A, B: TDecimal): longint;
var
  i: longint;
begin
  if A.Count <> B.Count then
    exit(ord(A.Count > B.Count) * 2 - 1);
  for i := A.Count - 1 downto 0 do
    if A.Digits[i] <> B.Digits[i] then
      exit(ord(A.Digits[i] > B.Digits[i]) * 2 - 1);
  Result := 0;
end;

function DecimalCompare(const A, B: TDecimal): longint;
begin
  if A.Negative <> B.Negative then
    exit(ord(B.Negative) * 2 - 1);
  Result := CompareMagnitude(A, B);
  if A.Negative then
    Result := -Result;
end;

function DecimalNegate(const A: TDecimal): TDecimal;
begin
  Result := A;
  Result.Negative := not A.Negative and not A.IsZero;
end;

function DecimalAdd(const A, B: TDecimal): TDecimal;
var
  i, Sign: longint;
begin
  Result := A;
  Sign := 1;
  if A.Negative <> B.Negative then
    Sign := -1;
  for i := 0 to B.Count - 1 do
  begin
    if i >= Result.Count then
    begin
      Result.Digits[i] := 0;
      Result.Count := i + 1;
    end;
    inc(Result.Digits[i], Sign * B.Digits[i]);
  end;
  Result.Normalise;
end;

function DecimalMultiply(const A, B: TDecimal): TDecimal;
var
  i, j: longint;
begin
  Result.Clear;
  if A.IsZero or B.IsZero then
    exit;
  for i := 0 to A.Count - 1 do
    for j := 0 to B.Count - 1 do
      inc(Result.Digits[i + j], A.Digits[i] * B.Digits[j]);
  Result.Count := A.Count + B.Count - 1;
  Result.Negative := A.Negative <> B.Negative;
  Result.Normalise;
end;

function DecimalDivide(const A, B: TDecimal): TDecimal;
var
  Remainder, Divisor: TDecimal;
  i, Digit: longint;
begin
  Result.Clear;
  Remainder.Clear;
  Divisor := B;
  Divisor.Negative := true;              { so that adding it subtracts }
  for i := A.Count - 1 downto 0 do
  begin
    Remainder.AppendDigit(A.Digits[i]);
    Remainder.Trim;
    Digit := 0;
    while CompareMagnitude(Remainder, Divisor) >= 0 do
    begin
      Remainder := DecimalAdd(Remainder, Divisor);
      inc(Digit);
    end;
    Result.AppendDigit(Digit);
  end;
  Result.Negative := A.Negative <> B.Negative;
  Result.Trim;
end;

end.
