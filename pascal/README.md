# eleven13 in Free Pascal

This is the emulator from [`pdp11/`](../pdp11) rewritten in Pascal. It has the same machines, devices, options and snapshot files, and runs about 150 times as fast: about 47 million instructions a second on a machine where the Python version does 0.3 million. The Python version stays as the reference that this one is tested against.

## Build and run

It needs only the compiler, Free Pascal 3.2 or later.

```sh
brew install fpc             # macOS; on Debian or Ubuntu: sudo apt install fpc
make -C pascal               # makes pascal/build/eleven13
cp images/RTV4RK.00 work.rk05
pascal/build/eleven13 --machine 11/20 --rk work.rk05 --boot rk
```

`eleven13 --help` lists the options. They are those of [the user manual](../docs/user-manual.md), without the windows (`--gui`, `--line2 4010`, `--engine`, `--baud`).

The machines run RT-11, RSX-11D V6.2 and 2.11BSD. The disk images of the last two are not in this repository:

```sh
pascal/build/eleven13 --machine 11/70 --memory 400000 --rp rsx11d.dsk --boot rp
pascal/build/eleven13 --machine 11/70 --memory 4000000 --rp 211bsd.dsk --boot rp   # type unix at the : prompt
```

## Stopping it

**Ctrl-E** stops the PDP-11, whatever it is doing, and gives the `@` prompt of the console monitor. All other keys, Ctrl-C included, go to the PDP-11.

| At the prompt | |
|---|---|
| `P` | go on |
| `G1000` | start at 1000; `G` alone starts at the current address |
| `1000/` | show the word at 1000; Enter alone shows the current one again |
| `1000\` | ask for a new value for the word at 1000 |
| `Q` | quit, and write the snapshot if there is `--save FILE` |

With `--debug` there are breakpoints, single steps and a disassembler as well; `?` lists the commands.

## Speed and time

When the PDP-11 waits for an interrupt, its time passes at the speed of real time, and the emulator uses hardly any of the host's processor. When it computes, it goes as fast as it can, so the PDP-11's clock then runs ahead of a wall clock. `--throttle` slows it down, and `--maxspeed` does not wait at all.

RT-11 looks for input in a loop instead of waiting for an interrupt. The emulator recognizes such a loop, because registers and memory become again what they were, and lets it run at the speed of real time too.

## Differences from the Python version

- There is no graphical window. `--console` chooses what the text output is translated for; `raw` passes on every character, NUL and DEL included, for a terminal emulator with a window of its own. The Python version's windows can run this emulator behind them, and do so when it has been built.
- `--line2` takes only a terminal device, not `4010`.
- Ctrl-C reaches the PDP-11, and Ctrl-E is the BREAK key. In the Python version Ctrl-C is BREAK with `--console odt` and `la36`.
- The monitor answers `?` to a bad address.
- The TQK11 tape controller works with the 2.11BSD driver. The Python version returns no credits to the driver, garbles the second step of the initialisation, reports data at a tape mark, and counts records and tape marks together when it skips files.
- A TQK11 transfer to an address without memory is reported as an error.
- The debugger names single-operand instructions correctly.

## Layout

`eleven13.pas` is the main program, and `src/` has a unit for each part. The comment at the top of a unit says which Python module it is the counterpart of.

| Units | |
|---|---|
| `systemclock`, `bus`, `board`, `machine`, `profiles` | the clock and its events, interrupt and DMA requests, memory and the I/O page, and putting a machine together |
| `cpu`, `cpubase`, `cpueis`, `cpufloat`, `cpucommercial`, `cpustate`, `mmu`, `floatarith`, `decimals`, `instructionset` | the processor |
| `dl11`, `kw11`, `pc11`, `dz11`, `rx11`, `rk11`, `rl11`, `rh70*`, `tm11`, `tqk11`, `vt11` | the devices |
| `diskimages`, `terminals`, `stateio`, `snapshot` | the host's files and terminal |
| `options`, `bootloader`, `monitor`, `debugger`, `disassembler` | the command line and what a person sees |

## Tests

```sh
make -C pascal test-tools                          # with range and overflow checks
uv run pytest pdp11/tests/test_pascal_port.py
```

The tests give random machine states, random programs for the disk and tape controllers, and six RT-11 boots to both versions, and compare everything afterwards: registers, memory, devices and the clock. `PASCAL_CASES` and `PASCAL_SEED` make them longer or different. The TQK11 is not compared, because it differs on purpose. It was tried by hand with 2.11BSD: `tar`, `dd` and `mt`.
