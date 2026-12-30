"""A made-up machine for a kernel test: a device tree, page tables and the CPUs to run on them.

No address or interrupt number here is a part's.
"""

import struct

import unicorn.arm64_const as A64

from bootbench import cp15, fdt, sysregs
from bootbench.emulator import Cpu
from bootbench.fdt import cells

RAM, RAM_SIZE = 0x40000000, 0x100000
MMIO = 0x10000000
MMIO_SIZE = 0x300000
GICD, GICC, RESET = MMIO + 0x200000, MMIO + 0x210000, MMIO + 0x7000
# Where each machine keeps its device tree and its page tables.
TREE, TABLES = RAM + 0x90000, RAM + 0x80000
# The virtual timer is PPI 11 in the tree, so its interrupt ID is 27.
RATE, TIMER_IRQ = 13_000_000, 27
# The interrupt of the board's own timer.
TIMER_LINE = 40
# Where the tables map the first byte of RAM a second time, as a kernel does.
HIGH64, HIGH32 = 0xFFFFFF8040000000, 0xC0000000


class Board:
    """The registers of a board: a word at `RESET` that ends the run, and a timer of its own."""

    start, size = MMIO, MMIO_SIZE

    def __init__(self, cpu):
        self.core = self.due = None
        self.detached = False
        self.models = []
        cpu.map_registers(self)

    def attach(self, base, size, model):
        self.models.append((base - MMIO, size, model))

    def detach(self):
        self.detached = True

    def next_event(self):
        return self.due

    def read(self, offset, size):
        for base, length, model in self.models:
            if base <= offset < base + length:
                return model.read(offset - base, size) or 0
        return 0

    def tick(self):
        pass

    def tick_timers(self):
        if self.due is not None and self.core.timer.counter() >= self.due:
            self.core.signal(TIMER_LINE, True)

    def wire(self, core):
        self.core = core
        return self

    def write(self, offset, size, value):
        if offset == RESET - MMIO:
            self.core.reset()
        for base, length, model in self.models:
            if base <= offset < base + length:
                model.write(offset - base, size, value)


class Tables64:
    """4 KiB page tables for 39-bit addresses, built in `uc`'s memory from `TABLES` up."""

    # A page's access flag, read-only, and EL0 may access.
    AF, RO, EL0 = 1 << 10, 1 << 7, 1 << 6
    PAGE, BLOCK = 3, 1

    def __init__(self, uc):
        self.uc, self.free = uc, TABLES + 0x1000
        uc.reg_write(A64.UC_ARM64_REG_TTBR0_EL1, TABLES)
        uc.reg_write(A64.UC_ARM64_REG_TTBR1_EL1, TABLES)
        # T0SZ and T1SZ of 25, and a 4 KiB granule in both halves.
        uc.reg_write(sysregs.SYSREG, (*sysregs.TCR_EL1, 2 << 30 | 25 << 16 | 25))

    def _descend(self, table, index):
        (descriptor,) = struct.unpack("<Q", self.uc.mem_read(table + 8 * index, 8))
        if not descriptor:
            descriptor, self.free = self.free | 3, self.free + 0x1000
            self.uc.mem_write(table + 8 * index, struct.pack("<Q", descriptor))
        return descriptor & ~0xFFF

    def map_gigabyte(self, va, pa, flags=AF):
        """Map the 1 GiB block that holds `va`, with one first-level descriptor."""
        entry = TABLES + 8 * (va >> 30 & 0x1FF)
        self.uc.mem_write(entry, struct.pack("<Q", pa | flags | self.BLOCK))

    def map_page(self, va, pa, flags=AF):
        table = self._descend(TABLES, va >> 30 & 0x1FF)
        table = self._descend(table, va >> 21 & 0x1FF)
        entry = table + 8 * (va >> 12 & 0x1FF)
        self.uc.mem_write(entry, struct.pack("<Q", pa | flags | self.PAGE))

    def turn_on(self):
        sctlr = self.uc.reg_read(sysregs.SYSREG, sysregs.SCTLR_EL1)
        self.uc.reg_write(sysregs.SYSREG, (*sysregs.SCTLR_EL1, sctlr | 1))


def make_cpu32():
    """A 32-bit CPU with RAM, and sections that map it and the registers to themselves, MMU off.

    RAM is also at `HIGH32`.
    """
    cpu = Cpu("arm", "cortex-a7")
    cpu.mem_map(RAM, RAM_SIZE)
    for va, pa in ((RAM, RAM), (HIGH32, RAM), *((at, at) for at in range(MMIO, GICD + 1, 1 << 20))):
        # A section that any mode may read, write and run.
        cpu.mem_write(TABLES + (va >> 20) * 4, struct.pack("<I", pa | 0xC02))
    cpu.uc.reg_write(cp15.CP15, (*cp15.TTBR0, TABLES))
    cpu.uc.reg_write(cp15.CP15, (*cp15.DACR, 0xFFFFFFFF))
    return cpu


def make_cpu64():
    """A 64-bit CPU with RAM, in EL1 with interrupts masked."""
    cpu = Cpu("arm64", "max")
    cpu.mem_map(RAM, RAM_SIZE)
    cpu.write("pstate", sysregs.EL1H_MASKED)
    return cpu


def make_tree(**nodes):
    """A kernel's device tree: two CPUs, the GIC, the timer, and each node given."""
    cpu = {"device_type": b"cpu\0"}
    return fdt.build(
        {
            "cpus": {"cpu@0": cpu, "cpu@1": cpu},
            "gic": {"compatible": b"arm,gic-400\0", "reg": reg(GICD) + reg(GICC)},
            "timer": {
                "clock-frequency": cells(RATE),
                "compatible": b"arm,armv8-timer\0",
                "interrupts": cells(1, 13, 8, 1, 14, 8, 1, TIMER_IRQ - 16, 8, 1, 10, 8),
            },
            **nodes,
        }
    )


def reg(base, size=0x1000):
    """One `reg` entry: two cells of address and two of size."""
    return cells(0, base, 0, size)
