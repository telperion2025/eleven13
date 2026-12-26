# TEKDEM

A demonstration for the [Tektronix 4010](../../docs/user-manual.md#8-the-tektronix-4010-graphics-terminal). `tekdem.rx01` is an RT-11 floppy disk with the source and the program. It runs on all four machines.

To change it, edit `TEKDEM.MAC` and rebuild the disk with RT-11's own assembler. The source goes in through the paper tape reader:

```sh
perl -pe 's/\n/\r\n/' TEKDEM.MAC > tekdem.pt
cp ../../images/RTV4RK.00 work.rk05
uv run eleven13 --machine 11/03 --rk work.rk05 --disk tekdem.rx01 --papertape tekdem.pt --boot rk
```

```
.COPY/ASCII PC: DX0:TEKDEM.MAC
.MACRO DX0:TEKDEM/OBJECT:DK:TEKDEM
.LINK/EXECUTE:DX0:TEKDEM DK:TEKDEM
```
