# bootbench

Boot real ARM firmware on a board you write in Python.

[Unicorn](https://www.unicorn-engine.org/) runs ARM instructions, and that is about all it does.
A boot ROM or a bootloader needs more of its core than that. bootbench adds it.

It is for the ARM A profile, 32-bit and 64-bit: the application processors that boot Linux. It does
not run Cortex-M or big-endian code.

**Use QEMU when it has your board**, or when you only want to run Linux: it is faster and more
complete. **Use [Renode](https://renode.io/)** for a microcontroller, or for several devices that
talk to each other. **Use [Qiling](https://qiling.io/)** to run a program of an operating system
without its kernel. **Use Unicorn by itself** to run one function. bootbench is for firmware whose
board nobody has modeled, when you want to boot it, watch it and change it.

## Setup

You need macOS or Linux, and [uv](https://docs.astral.sh/uv/).

```sh
git clone https://github.com/bboe/bootbench
cd bootbench
uv run pytest
```

On a computer with an arm64 CPU, some 32-bit NEON code ends the whole program with `SIGILL`. That
is a fault of Unicorn 2.1.4, and [`vendor/unicorn`](vendor/unicorn/README.md) has a build without it.

## Limits

- One core runs at a time.
- Nothing keeps real time, so a run cannot confirm a timing.
- A 32-bit CPU is a Cortex-A7, and a 64-bit one a Cortex-A57 or Unicorn's `max`.
- The caches and EL2 are not modeled.
- It is no sandbox. Do not run firmware that you expect to attack your computer.

## Status

It is young: names that a machine uses can change before version 1.0.

bootbench was written with Claude, an AI model, as its commits say. Each one passes the tests, the
type checker and the linter. To work on it, start with [CLAUDE.md](CLAUDE.md), which is for people
too.

## License

Copyright (C) 2026 Bryce Boe

[GNU General Public License](LICENSE), version 2 or, at your option, any later version. Unicorn is
under version 2 of it.
