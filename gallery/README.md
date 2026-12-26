# A gallery of computer art

A BCPL program that draws on a Tektronix 4010 in the style of three artists who worked with computers in the 1960s and 1970s. The programs are new, not copies of theirs.

![Gravel, Squares and Cubes, drawn by an 11/03](gallery.png)

| | After | What happens |
|---|---|---|
| 1 | Georg Nees, [*Schotter*](https://collections.vam.ac.uk/item/O221321/schotter-print-nees-georg/) (Gravel), 1968-70 | Rows of squares turn and slip more and more towards the bottom |
| 2 | Vera Molnár, [*(Des)Ordres*](https://infiniteimages.toledomuseum.org/collection/desordres), 1974 | Squares inside squares; some are left out, and some corners stray |
| 3 | Manfred Mohr, [*Cubic Limit*](https://emohr.com/cubic_limit_1.html), 1973-77 | A turning cube gains its 12 edges one by one |

## Start

From the top folder, with copies of the disks because RT-11 writes to them:

```sh
cp images/RTV4RK.00 work.rk05
cp gallery/gallery.rx01 gallery.rx01
uv run eleven13 --machine 11/03 --rk work.rk05 --disk gallery.rx01 --boot rk --console vt52 --line2 4010
```

```text
.RUN DX0:ART
```

At `Picture?`, type 1, 2 or 3 for a new picture, RETURN for another of the same kind, or `Q` to quit. The number under a picture brings it back: `1 1968` always draws the same gravel. With `--console 4010` and no second line, everything happens on the one screen.

## Changing it

| File | |
|---|---|
| `ART.BCP` | the questions and the captions |
| `GRAVEL.BCP`, `SQUARE.BCP`, `CUBES.BCP` | one picture each |
| `build.py` | makes `gallery.rx01`, with the [BCPL compiler](../bcpl/README.md) |

After a change, run `uv run python gallery/build.py`. The sources are on the floppy too. On the PDP-11, once the compiler is on the system disk, `RUN BCPL DX0:ART` makes the program again.
