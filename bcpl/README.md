# BCPL for RT-11

A BCPL compiler that runs on the PDP-11 itself, under RT-11, and makes programs in PDP-11 machine code. It is written in BCPL and compiles itself on an 11/03 with 56 KB. It is a new program, not a version of Martin Richards's compiler.

![A surface drawn by SURF.BCP on a Tektronix 4010](surf.png)

## Start

Work on copies of the disks, because RT-11 writes to them:

```sh
cp images/RTV4RK.00 work.rk05
cp bcpl/bcpl.rx01 bcpl.rx01
uv run eleven13 --machine 11/03 --rk work.rk05 --disk bcpl.rx01 --boot rk
```

Copy the compiler to the system disk once:

```text
.COPY DX0:(BCPL.SAV,BCPLRT.SAV,LIBHDR.BCP,TEK.BCP) SY:
```

Write a program with one of RT-11's editors. `SET EDIT K52` chooses the screen editor for a VT52 and `SET EDIT KED` the one for a VT100; then `EDIT/CREATE SQUARE.BCP` begins a new file.

```bcpl
GET "LIBHDR"

LET START() BE
$( LET N = 0
   WRITES("How many? ")
   N := READN()
   FOR I = 1 TO N DO WRITEF("%I3 squared is %I5*N", I, I*I)
$)
```

Compile it and run it:

```text
.R BCPL
*SQUARE
6324 bytes; the compiler had 5640 words left
.RUN SQUARE
```

| Type at `*` | Result |
|---|---|
| `PROG` | compiles PROG.BCP and makes PROG.SAV |
| `DX1:OUT=PROG` | gives the program another name or disk |
| `OUT=PROG,BASE.SAV` | adds PROG to BASE.SAV, a program compiled earlier, in place of the run time system |

`RUN BCPL PROG` does the same on one line. The compiler looks for `BCPLRT.SAV` and for the files that `GET` names first on the disk of the source, and then on SY:. There is no separate link step.

## Demos

HELLO and QUEENS write text. SPIRO, SURF and TREE draw on a Tektronix 4010; TREE lets you plant trees with the crosshair. They are on the floppy ready to run, for example `RUN DX0:QUEENS`.

The drawing library `TEK.BCP` uses the 4010 on the second serial line, at 176500, if the machine has one there. Otherwise it draws on the console, which must then be a 4010. The emulator's own 4010 window, with `--console 4010` and `--line2 4010`, comes with pull request 20.

## The language

It is the BCPL of the 1979 book by Richards and Whitby-Strevens. Upper and lower case are the same in names and keywords. `{ }` can be used for `$( $)`, and `S%I` is byte I of the string S. A word has 16 bits, and there are no types: a value is a number, a truth value, a character, or the address of a word.

These points may surprise you:

- `N = X>>9` means `(N = X)>>9`: relations bind more tightly than shifts.
- A line that begins with an operator continues the expression of the line before, except with `!` and `(`.
- A procedure can use the local variables of an outer procedure only if they are `STATIC`.
- Procedures can call those further down in the file without `AND`.
- If a call leaves arguments out, do not assign to those parameters. There is room for them only if the compiler already knew the procedure, and never in a call through a global.
- An index is not checked, and neither is an address.

Not included: floating point, `SLCT` and `OF`, conditional compilation, `<>`, and assignments such as `+:=`.

At a syntax error the compiler stops. It lists up to 20 other errors, with their lines, and then makes no program. A program stops with a message if it divides by zero, runs out of stack or calls a global that has no value.

## The library

`GET "LIBHDR"` declares it. Use the globals from `UG` (150) to 399 for your own.

| | |
|---|---|
| Characters | `RDCH() UNRDCH() WRCH(C)`; `RDCH` gives `ENDSTREAMCH` at the end of a file |
| Keyboard | `RAWKEYS(TRUE)`: each key arrives at once and without echo; `KEYIN()` |
| Writing | `WRITES(S) WRITEN(N) WRITED(N,W) WRITEU(N,W) WRITEOCT(N,D) WRITEHEX(N,D) NEWLINE() NEWPAGE()` |
| `WRITEF(F,...)` | `%S` string, `%C` character, `%N` number, `%I5` in 5 places, `%U5` without sign, `%O6` octal, `%X4` hexadecimal, `%%` |
| Reading numbers | `READN()`; the character after the number is in `TERMINATOR` |
| Files | `FINDINPUT("DX1:A.TXT") FINDOUTPUT(S) SELECTINPUT(F) SELECTOUTPUT(F) INPUT() OUTPUT() ENDREAD() ENDWRITE() DELETEFILE(S)`; the first two give 0 if they fail |
| Store | `GETVEC(N) FREEVEC(V) MAXVEC()`; `GETVEC` gives 0 if there is no room |
| Strings | `GETBYTE PUTBYTE PACKSTRING UNPACKSTRING COMPSTRING CAPITALCH` |
| Other | `MULDIV(A,B,C)` is A\*B/C with a long product; `RANDOM(N)` is 1 to N; `RANDSEED TIME APTOVEC LEVEL LONGJUMP STOP ABORT` |

`TEK.BCP` has `ERASE MOVETO DRAWTO PLOTTEXT CROSSHAIR SINE COSINE`. Its first lines explain them. Put `GET "TEK"` after `GET "LIBHDR"`.

## Where it runs

| | |
|---|---|
| RT-11 V4, single job | tested on the 11/03, 11/20, 11/70 and 11/94 |
| RT-11 V5.3, FB monitor | tried by hand on the 11/70. The compiler has less room there, so it can not compile itself |

Programs use the `MUL` and `DIV` instructions if the machine has them. A single procedure can have about 1700 words of code.

## Files on the PDP-11 and on your computer

`rt11disk.py` copies files to and from RT-11 disk images. The emulator must not be running with the image.

```sh
python3 bcpl/rt11disk.py new my.rx01
python3 bcpl/rt11disk.py put my.rx01 SQUARE.BCP
python3 bcpl/rt11disk.py dir my.rx01
python3 bcpl/rt11disk.py get my.rx01 SQUARE.BCP
```

## Changing the compiler

| File | |
|---|---|
| `BCPL.BCP`, `BCPLB.BCP` | the compiler; the second is the code generator |
| `BCPLRT.MAC` | the run time system, in MACRO-11 |
| `BLIB.BCP`, `LIBHDR.BCP` | the library, and its declarations |
| `TEK.BCP`, `demos/` | drawing library and demos |
| `bootstrap.py` | runs the compiler on your computer, by translating BCPL to Python |
| `build.py` | makes `bcpl.rx01` from all of these |

After a change, run `uv run python bcpl/build.py`. RT-11's own MACRO assembles the run time system on the emulated 11/03, which takes most of the minute. With `--check`, the 11/03 also compiles the compiler, and the result must be the same as the one made on your computer.

On the PDP-11 alone, with the floppy in DX0: and an empty one in DX1:, this compiles the compiler:

```text
.RUN DX0:BCPL DX1:BCPL=DX0:BCPL
```
