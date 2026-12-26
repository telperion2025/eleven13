# FORTRAN IV for RT-11

A FORTRAN IV compiler that runs on the PDP-11 itself, under RT-11, on an 11/03 with 56 KB. It is a new program written in [BCPL](../bcpl/README.md), not a version of DEC's compiler. It makes `.OBJ` files in RT-11's format, so RT-11's own LINK, LIBR and SYSLIB work with it, and so do routines in MACRO. The language is meant to be close enough to DEC's FORTRAN that programs from the 1970s compile as they are.

![The surface sin(r)/r, drawn by WAVE.FOR on a Tektronix 4010](wave.png)

## Start

Work on copies of the disks, because RT-11 writes to them:

```sh
cp images/RTV4RK.00 work.rk05
cp fortran/fortran.rx01 fortran.rx01
uv run eleven13 --machine 11/03 --rk work.rk05 --disk fortran.rx01 --boot rk
```

Copy the compiler and its library to the system disk once:

```text
.COPY DX0:FORTRA.SAV SY:
.COPY DX0:FORLIB.OBJ SY:
```

Write a program with one of RT-11's editors, for example `EDIT/CREATE SQUARE.FOR` after `SET EDIT KED` (for a VT100) or `SET EDIT K52` (for a VT52). Statements begin in column 7, or after a tab.

```fortran
      TYPE 10
10    FORMAT('$HOW MANY? ')
      ACCEPT *,N
      DO 20 I=1,N
20    TYPE 30,I,SQRT(FLOAT(I))
30    FORMAT(I5,F12.6)
      END
```

RT-11's own commands compile, link and run it:

```text
.FORTRAN SQUARE
.LINK SQUARE,FORLIB
.RUN SQUARE
```

`EXECUTE SQUARE/LINKLIBRARY:FORLIB` does all three. `RUN FORTRA` with a line such as `*DX1:OBJ=DX0:SOURCE` at its prompt lets you choose names and disks. Error messages give the number of the line.

## Demos

| Program | |
|---|---|
| `ROOTS` | solves cubic equations |
| `WAVE` | draws the picture above |
| `PLTX.FOR` | lets the DECUS plotting package 11-431 draw on a 4010, see below |

`RUN DX0:WAVE` draws on the 4010 on the second serial line, at 176500, if the machine has one there. Otherwise it draws on the console, which must then be a 4010. The emulator has a 4010 in a window: add `--line2 4010 --console vt52` for a second line, or use `--console 4010` alone.

## The language

All of FORTRAN IV (ANSI X3.9-1966) but `DOUBLE PRECISION` and `COMPLEX`, with the additions of DEC's RT-11 FORTRAN that programs use:

- `INTEGER` (16 bits), `REAL` (32 bits, about 7 digits, up to 1.7E38), `LOGICAL`, `LOGICAL*1` and `BYTE`. `INTEGER*4` has room for 32 bits, but the arithmetic uses 16.
- `IMPLICIT`, `COMMON`, `EQUIVALENCE`, `DATA` with implied loops, `EXTERNAL`, `BLOCK DATA`, `PROGRAM`, arrays with up to 7 subscripts and with sizes that are arguments.
- Any integer expression as a subscript or as a limit of `DO`. Integers and reals can be mixed.
- `.XOR.` and `.EQV.`; `.AND.` and the like also work on the bits of integers.
- Texts as `'TEXT'` or `4HTEXT`, octal constants as `"177`, comments after `!`, and `D` in column 1 for a comment.
- `TYPE`, `ACCEPT` and `PRINT`; `READ` and `WRITE` with `END=` and `ERR=`, with a format, with `*` or without either; `ENCODE` and `DECODE`.
- `OPEN`, `CLOSE`, `REWIND`, `BACKSPACE`, `ENDFILE`, `DEFINE FILE` and direct access such as `READ(3'N)`.
- Formats with I, O, F, E, D, G, L, A, H, quotes, X, T, P, `$`, `/`, `:` and Q.

`DOUBLE PRECISION` and `COMPLEX` give an error message.

Not in it either: `ENTRY`, `VIRTUAL` arrays outside the normal memory (`VIRTUAL` is the same as `DIMENSION`), and a listing.

Units 5 and 7 are the terminal and unit 6 is the printer LP:, or the terminal if RT-11 has no printer. Other units are files with names such as FTN1.DAT. `ASSIGN DX1: 6` before the program starts sends unit 6 to a file on DX1:, and `OPEN` or `CALL ASSIGN` choose any file.

## The library

| | |
|---|---|
| Real | `ABS AINT AMOD SIGN DIM AMAX1 AMIN1 SQRT SIN COS ATAN ATAN2 EXP ALOG ALOG10 TANH RAN SECNDS` |
| Integer | `IABS MOD ISIGN IDIM MAX0 MIN0` |
| Mixed | `FLOAT IFIX INT AMAX0 AMIN0 MAX1 MIN1` |
| Subroutines | `ASSIGN CLOSE DATE IDATE TIME RANDU EXIT` |
| Drawing on the screen | `INITT ERASE NEWPAG MOVABS DRWABS PNTABS MOVREL DRWREL PNTREL ANMODE AOUTST ANCHO HOME BELL SCURSR SEELOC FINITT` |
| Drawing in your units | `DWINDO TWINDO MOVEA DRAWA POINTA MOVER DRAWR POINTR VCURSR` |

The names for drawing are those of Tektronix's Terminal Control System of the time. `CALL DWINDO(XMIN,XMAX,YMIN,YMAX)` says which part of your coordinates the screen shows. Lines are cut off at its sides. FORTEK.MAC and FORTCS.FOR describe the arguments.

RT-11's SYSLIB adds routines for texts, files and the machine itself, such as `SCOPY`, `CONCAT` and `IPEEK`. LINK finds them by itself.

The arithmetic uses the FP11 or the FIS instructions if the machine has them, and subroutines if not. The results are the same.

A routine in MACRO is called with DEC's convention: R5 is the address of a list with the number of arguments and then their addresses, and a function leaves its result in R0, or R0 and R1.

## Programs from DECUS

These are on disks in [images/](../images/).

**DECUS 11-431, plotting package, 1979.** It was written for a plotter on a PDP-11/34. All of it compiles as it is. With `PLTX.FOR` in place of its own `PLTX`, which sends the steps to the plotter, it draws on the 4010:

![Two of the package's test programs](decus.png)

**DECUS 11-461, FEP2, 1980.** It finds the bending of beams and plates with finite elements. All 35 files compile as they are. In `FMAIN.FEP` the array `Q(5200)`, and the 5200 two lines after it, must become 3000: the programs that this compiler makes are larger than DEC's, and else there is no room for them on the 11/03. The disk also has the output of a calculation from 1980 for a beam of 48 elements. The 11/03 gives the same 568 lines; numbers differ at most in their fourth digit, except for those that should be zero.

The Votrax speech program (11-375) and the virtual terminal (11-417) compile too, but they need hardware that the emulator does not have.

## How it is made

| File | |
|---|---|
| `FORTRA.BCP`, `FORTRB.BCP` | the part of the compiler that stays in memory |
| `FORTR1.BCP` | overlay for declarations and `DATA` |
| `FORTR2.BCP` | overlay for the other statements |
| `FORHDR.BCP` | what they have in common |
| `FORIO.MAC`, `FOROPN.MAC`, `FORREW.MAC` | input and output |
| `FORABS`, `FORMAX`, `FORELE`, `FORRAN`, `FOREXI`, `FORTIM`, `FORSEC`, `FORDAT` | functions and small subroutines |
| `FPMATH.MAC` | real numbers; BCPL uses it as well |
| `FORTEK.MAC`, `FORTCS.FOR` | the 4010 |
| `build_fortran.py` | makes `fortran.rx01` from all this, in a few minutes |

The compiler reads each program unit several times. The first time it takes in the declarations; after that it repeats until it knows which jumps are too long for a branch instruction, and then it writes the object module.
