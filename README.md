# bootbench

Boot real ARM firmware on a board you write in Python.

[Unicorn](https://www.unicorn-engine.org/) runs ARM instructions, and that is about all it does.
A boot ROM, a bootloader or a Linux kernel needs more of its core than that. bootbench adds it,
so what you write is only the board: where its memory is, and what its registers answer.

```python
# board.py
import struct

PROGRAM = struct.pack(
    "<4I",
    0xE3A00201,  # mov r0, #0x10000000
    0xE3A01021,  # mov r1, #'!'
    0xE5801000,  # str r1, [r0]
    0xEAFFFFFE,  # b .
)


class Uart:
    start, size = 0x10000000, 0x1000

    def read(self, offset, size):
        return 0

    def write(self, offset, size, value):
        print(chr(value))


def run(emulator, options):
    cpu = emulator.cpu("arm")
    cpu.map_ram(0x80000000, 0x100000)
    cpu.map_registers(Uart())
    cpu.mem_write(0x80000000, PROGRAM)
    print(cpu.run(0x80000000, code=[(0x80000000, len(PROGRAM))], seconds=5))
    cpu.report()  # what the probes kept
```

```console
$ uvx bootbench run --machine board.py
!
parked at 0x8000000c: a branch to itself
```

It is for the ARM A profile, 32-bit and 64-bit: the application processors that boot Linux. It does
not run Cortex-M or big-endian code.

## What it adds to Unicorn

| Unicorn alone | bootbench |
| --- | --- |
| reports an exception to a hook | takes it, for a Linux kernel: its own handlers run, with the fault's address and cause |
| has no interrupts, and drops writes to its timer's control register | a GICv2 and the virtual timer, for a Linux kernel. An idle one skips to the next event |
| cannot be stopped anywhere and run on exactly | stops where a block starts, so that a kernel runs in slices |
| has no EL3 | the registers and the calls that firmware such as TF-A's BL31 needs there |
| has one CPU, which does not change its width | 32-bit and 64-bit CPUs that share memory and hand over to each other |
| gives raw hooks | probes: who wrote there, what a call was given, the last instructions |

**Use QEMU when it has your board**, or when you only want to run Linux: it is faster and more
complete. **Use [Renode](https://renode.io/)** for a microcontroller, or for several devices that
talk to each other. **Use [Qiling](https://qiling.io/)** to run a program of an operating system
without its kernel. **Use Unicorn by itself** to run one function. bootbench is for firmware whose
board nobody has modeled, when you want to boot it, watch it and change it.

When bootbench lacks something that Unicorn has, `cpu.uc` is the Unicorn instance.

## Setup

You need macOS or Linux, and [uv](https://docs.astral.sh/uv/). `uvx` runs bootbench from PyPI, with
nothing to install first:

```sh
uvx bootbench run --machine board.py
```

`uvx --with PACKAGE bootbench` adds a package that your machine imports, or that holds it. To have
`bootbench` as a command of its own, use `uv tool install bootbench`.

The examples and the tests need a clone, where `uv run bootbench` runs the clone's own code:

```sh
git clone https://github.com/bboe/bootbench
cd bootbench
uv run pytest
```

On a computer with an arm64 CPU, some 32-bit NEON code ends the whole program with `SIGILL`. That
is a fault of Unicorn 2.1.4, and [`vendor/unicorn`](https://github.com/bboe/bootbench/blob/main/vendor/unicorn/README.md) has a build without it. Kernels also boot faster on that build.

## Examples

Each is one file in [`examples/`](https://github.com/bboe/bootbench/tree/main/examples/).

**[`hello.py`](https://github.com/bboe/bootbench/blob/main/examples/hello.py)** is the smallest board: a CPU, some memory and a serial port.
Start here to write your own.

```console
$ uv run bootbench run --machine examples/hello.py
hello from an emulated board
parked at 0x80000018: a branch to itself
```

**[`firmware.py`](https://github.com/bboe/bootbench/blob/main/examples/firmware.py)** takes a first look at firmware for a board that you know
little about. When a run hangs, the register it read most is what it waits for. Answer that one,
and go on to the next. Here is firmware of eleven instructions to try it on. It waits for a serial
port to be ready, and then prints:

```console
$ printf '\001\002\240\343\024\020\220\345\040\000\021\343\374\377\377\012\157\020\240\343' > fw.bin
$ printf '\000\020\200\345\153\020\240\343\000\020\200\345\012\020\240\343\000\020\200\345\376\377\377\352' >> fw.bin
$ uv run bootbench run --machine examples/firmware.py image=fw.bin at=80000000 uart=10000000
stopped after 5.0 s
pc=0x80000004
register 0x10000014 was read 10595993 times
$ uv run bootbench run --machine examples/firmware.py image=fw.bin at=80000000 uart=10000000 \
    answer=10000014=20
ok
parked at 0x80000028: a branch to itself
pc=0x80000028
register 0x10000014 was read 1 times
```

**[`chain.py`](https://github.com/bboe/bootbench/blob/main/examples/chain.py)** boots as many parts do: a 32-bit boot ROM copies firmware out
of flash, and resets the core into 64-bit code. A probe shows who wrote the first word of it:

```console
$ uv run bootbench run --machine examples/chain.py --wrote 40000000
WROTE| 0xd2a20000 to 0x40000000 from pc=0x10
the ROM reset the core into 64-bit code at 0x40000000
64
parked at 0x40000020: a branch to itself
```

**[`alpine64.toml`](https://github.com/bboe/bootbench/blob/main/examples/alpine64.toml)** boots a stock 64-bit Linux kernel to a program in user
space, in about half a minute. Its board is [`bootbench.virt`](https://github.com/bboe/bootbench/blob/main/bootbench/virt.py). A TOML file
gives a machine and its options, so that they need not be typed:

```console
$ url=https://dl-cdn.alpinelinux.org/alpine/v3.20/releases/aarch64/netboot
$ curl -fL -O $url/vmlinuz-virt -O $url/initramfs-virt
$ uv run bootbench run examples/alpine64.toml
[    0.000000] Booting Linux on physical CPU 0x0000000000 [0x411fd070]
...
[    1.677909] Run /bin/busybox as init process
Linux (none) 6.6.134-0-virt #1-Alpine SMP PREEMPT_DYNAMIC aarch64 Linux
[    1.700984] reboot: Power down
the kernel turned the board off
stopped after 0.0 s, by a hook or at a wfi nothing wakes
```

**[`alpine32.toml`](https://github.com/bboe/bootbench/blob/main/examples/alpine32.toml)** does the same with a stock 32-bit kernel, on the same
board:

```sh
url=https://dl-cdn.alpinelinux.org/alpine/v3.20/releases/armv7/netboot
curl -fL -O $url/vmlinuz-lts -O $url/initramfs-lts
uv run bootbench run examples/alpine32.toml
```

## Probes

They work with any machine. Each can be given again, and goes on every CPU of the run, but for
`--stub` and `--trace`, which go on the first. `--watch` and `--trace` print what they kept when the
machine calls `cpu.report()`. Addresses are hex.

| option | does |
| --- | --- |
| `--wrote ADDR[-END]` | report every write there, with the pc that made it |
| `--read ADDR[-END]` | the same for reads: the first three of each address |
| `--peek ADDR` | report `lr` and the first six arguments each time an address is reached |
| `--watch ADDR` | count how often an address is reached |
| `--stub ADDR=VALUE` | replace a function with `return VALUE` |
| `--trace N` | keep the last N program counters and print them at the end |

`--trace` makes a run many times slower, as it stops at every instruction. `--wrote` and `--read`
cost less, and the others next to nothing.

Ctrl-C ends a run early, and it still prints its report. A second Ctrl-C ends the program. The
command fails when the last run of any CPU ended at a fault.

## Writing a machine

A machine is a module, or a Python file, with `run(emulator, options)`. It needs to import
nothing of bootbench. [docs/machines.md](https://github.com/bboe/bootbench/blob/main/docs/machines.md) lists what it is given.

## Limits

- Only a Linux kernel takes its exceptions and interrupts. Other code that makes a call with `svc`,
  or waits for an interrupt, ends the run, or has its machine answer.
- One core runs at a time. A kernel is shown a device tree with one CPU.
- Nothing keeps real time, so a run cannot confirm a timing.
- A 32-bit CPU is a Cortex-A7, and a 64-bit one a Cortex-A57 or Unicorn's `max`.
- A Linux kernel must use pages of 4 KiB. A 32-bit one must be ARM code, not Thumb, and without LPAE.
- The caches and EL2 are not modeled.
- It is no sandbox. Do not run firmware that you expect to attack your computer.

## Status

It is young: names that a machine uses can change before version 1.0. The support for firmware at
EL3 has tests and no example yet. The rest boots the kernels above.

bootbench was written with Claude, an AI model, as its commits say. Each one passes the tests, the
type checker and the linter. To work on it, start with [CLAUDE.md](https://github.com/bboe/bootbench/blob/main/CLAUDE.md), which is for people
too.

## License

Copyright (C) 2026 Bryce Boe

[GNU General Public License](https://github.com/bboe/bootbench/blob/main/LICENSE), version 2 or, at your option, any later version. Unicorn is
under version 2 of it.
