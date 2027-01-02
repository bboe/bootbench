# Machines

A machine is what bootbench runs: a module, or a Python file, that knows a board.

- `run(emulator, options)` builds the board and runs it. `options` holds the words that were
  given for each name, as a list of strings: `{"image": ["fw.bin"]}`.
- `describe()`, if there is one, returns text for `--help`.

The machine needs to import nothing of bootbench. It goes by the names on this page, which
can change before version 1.0. [`examples/`](../examples/) has small machines, which import
`Emulator` only to annotate `run`, and [`bootbench/virt.py`](../bootbench/virt.py) is one that
boots Linux.

## The emulator

| name | gives |
| --- | --- |
| `emulator.cpu(arch, *, model=None, features=())` | a CPU with nothing mapped. `arch` is `arm` or `arm64`. `model` is `cortex-a7`, `cortex-a57` or `max` |
| `emulator.deadline(seconds)` | a budget of wall clock: what is `left()`, whether it is `over()`, and `slice(length)`, the next slice of it. 0 is no limit |
| `emulator.interrupted` | whether the user pressed Ctrl-C |

`features` names what the part has and Unicorn lacks:

| feature | is |
| --- | --- |
| `el1` | a 64-bit start in EL1 with interrupts masked, as firmware leaves a kernel |
| `gicv3` | the GICv3 CPU interface, in a 32-bit core |
| `rmr` | the warm reset of a 32-bit core into 64-bit code. The run ends there, and `cpu.warm_reset.regs` holds r0-r12 |
| `wide-moves` | the 64-bit coprocessor moves of a 32-bit core |

## A CPU

| memory | |
| --- | --- |
| `map_ram(start, size, below=None)` | maps DRAM. With `below`, it is the memory of that other CPU, which is how a stage finds what the last one left. That CPU must have mapped the same range with `map_ram`: otherwise the memory is new |
| `mem_map(start, size)` | maps memory of the CPU's own |
| `map_rom(start, data)` | maps data that a write leaves as it is, with zeros up to a whole page. Code runs from it |
| `map_missing(whom, when)` | maps each page that nothing maps when it is reached, if `when()` says so. It reads 0, and is reported as reached by `whom` |
| `copy_memory(below, regions)` | copies what this CPU and `below` both map of each `(start, size)` |
| `share_memory(other, region, sources)` | maps `region` here and in `other`, which maps it already, on one memory. It holds what the CPUs in `sources` do there, the last one on top |
| `mem_read(address, size)`, `mem_write(address, data)` | read and write it. They raise a `LookupError` where nothing is mapped |
| `ctl_remove_cache(address, end)` | drops the translation of code that a write has replaced |

Each range that is mapped is whole pages of 0x1000, and free. Anything else is a `ValueError`.

| registers | |
| --- | --- |
| `map_registers(registers)` | gives a range to an object with `start`, `size`, `read(offset, size)` and `write(offset, size, value)`. A read that returns None reads 0 |
| `read(name)`, `write(name, value)` | reach the CPU's own: `r0`-`r12`, `sp`, `lr`, `pc`, `cpsr`, `spsr`, `sctlr` and `ttbr0`, or `x0`-`x30`, `sp`, `pc`, `pstate` and `cpacr_el1` |

While a register is answered, `pc` reads as the start of the block of code that reached it.

| runs | |
| --- | --- |
| `run(begin, until=None, ...)` | runs, and returns why the run ended |
| `stop()` | ends the run, from anything that it calls |
| `on_address(address, act, end=None)` | calls `act(address)` each time the CPU gets there, or to any address up to `end` |
| `on_block(start, end, act)` | calls `act(address)` for each block that starts in the range |
| `on_new_block(start, end, act)` | the same, but only before a block first runs, so a loop costs nothing |
| `on_exception(act)` | calls `act(trap)` for each exception. The CPU does not take it: only a kernel, below, has vectors. A trap is a number, with `smc` and, on a 64-bit CPU, `undefined`. On a 32-bit one an undefined instruction ends the run as a fault |
| `report()` | prints what the probes kept: `--watch` and `--trace` show nothing without it |
| `report_unmapped()` | has an access that nothing maps printed as it ends the run |

`run` takes these by name:

- `seconds` and `count`, of instructions, are its budget.
- `code` is the `(start, size)` ranges to look in for branches to themselves, where the run ends.
- `taken` is an address where a hook gives the CPU to other code. A branch to itself there does not
  end the run.
- `exits` is more addresses to stop at.
- `at_block=True` stops at the end of `seconds` exactly where a block starts.

Bit 0 of `begin` starts the run in Thumb, as for a `bx`.

What it returns prints as text, and has `pc`. It is `parked` at a branch to itself, `reached` for
`until`, or `stopped` by the budget or a hook. It is `cut` when a stop at a block ended it, so
that a run from its `resume` goes on exactly. `resume` is `pc`, with bit 0 set in Thumb.

A hook that is added while the CPU runs is not called in code that already ran, until the next run.

`cpu.uc` is the CPU's Unicorn instance, for what is not on this page. Its hooks and registers are
yours to use.

## EL3

`cpu.el3(midr=None)` keeps what a core has at EL3, for firmware that runs there. `midr` is what the
core's MIDR reads.

| name | does |
| --- | --- |
| `install(load, image, on_eret)` | hooks what needs a stand-in in the firmware at `load`. Its `eret` calls `on_eret(address)` |
| `enter_el1()` | returns from EL3 to `elr`, with `spsr`. `non_secure` is whether that is the normal world |
| `access(pc)` | answers an undefined trap at `pc`. False when that is no register move |
| `take_smc(pc)` | takes an SMC that returns to `pc` into the firmware's vectors, on the stack `sp`. Set `sp` at each `eret` |
| `enter_vector(pc, spsr)` | the same, for an SMC that another CPU made |
| `reset()` | does what a reset of the core does |
| `word(address)`, `skipped` | the instruction there, and how often each access was answered |

## A kernel

`cpu.kernel64(tree, entry, attach=..., wire=...)` and `cpu.kernel32(...)` model what a Linux
kernel needs of its core: exceptions, a GICv2 and the virtual timer, at the addresses that its
device tree gives.

- `attach(base, size, model)` puts a model on the board's registers. The kernel puts its own
  interrupt controller there. A model has `read` and `write`, as registers do.
- `wire(core)` returns the board's devices.
- `smc(pc, cpsr, regs)`, for a 32-bit kernel, answers its calls into firmware: it returns r0-r3, or
  None to end the run. `regs` is x0 up, as EL3 sees them.

| `core` has | |
| --- | --- |
| `memory` | what a DMA reaches |
| `nodes` | the device tree's nodes, by path. `first(text)` and `matching(text)` find them by `compatible`, and each has `base()` and `cells(name)` |
| `signal(irq, level)` | drives an interrupt |
| `timer` | the CPU's timer, whose `counter()` runs at `rate` |
| `pc()` | where the kernel is |
| `stop()` | ends the slice |
| `reset()` | ends the run, as the board's own reset does |

| the devices have | |
| --- | --- |
| `tick()` | do their own work, between two slices |
| `tick_timers()` | raise the interrupt of each timer that is due |
| `next_event()` | what the counter reads when the next of those timers is due, or None |
| `detach()` | the run is over |

A 64-bit kernel runs in slices, on the machine's loop:

- `cpu.run` with `at_block=True` and `exits=kernel.exits`, for `kernel.slice` seconds.
- `kernel.deliver(trap)`, from `on_exception`, takes an exception into the kernel's vectors.
- `kernel.resume(idle)`, after each slice, is False when the kernel cannot go on. `idle` is whether
  the slice ended early.
- `kernel.wake()`, in place of a slice when firmware powered the core down, waits for what wakes it.
- `kernel.poll_log()` prints what is new in the kernel's log, and `kernel.detach()` ends the run. The
  log is found in memory for Linux before 5.10. A later kernel has to print to a UART.

`virt.py` shows the whole of it, and of a 32-bit kernel.

A 32-bit kernel has a loop of its own: `kernel.run(entry, seconds=0)`, and then
`kernel.report()`. `kernel.reset` is whether the board's reset ended the run.

## How it works

| in `bootbench/` | holds |
| --- | --- |
| `__main__.py` | the command |
| `emulator.py` | what a machine is given |
| `protocols.py` | what the emulator asks of the objects a machine gives it |
| `emu.py`, `blockstop.py` | the run loop, and an exact stop |
| `probes.py` | the debug probes |
| `ram.py`, `window.py` | memory that CPUs share, and registers |
| `cpu.py`, `cp15.py`, `sysregs.py` | what Unicorn's CPUs lack |
| `el3.py` | EL3, for firmware that runs there. Unicorn runs it at EL1, so each access to an EL3 register traps and is answered |
| `kernel/` | a kernel in slices, its exceptions, its interrupt controller and its timer |
| `fdt.py`, `printk.py` | a device tree, and a kernel's log |
| `virt.py` | a made-up board for a stock kernel, 32-bit or 64-bit |

Unicorn keeps no time. A kernel gets a counter that follows the computer's clock, more slowly.
When the kernel idles, the counter jumps to the next timer event.
