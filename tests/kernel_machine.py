"""Page tables for a kernel test, and the CPU to run on them. No address here is a part's."""

import struct

import unicorn.arm64_const as A64

from bootbench import sysregs
from bootbench.emulator import Cpu

RAM, RAM_SIZE = 0x40000000, 0x100000
# Where the tables map the first byte of RAM a second time, as a kernel does.
HIGH64 = 0xFFFFFF8040000000
# Where the page tables are.
TABLES = RAM + 0x80000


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


def make_cpu64():
    """A 64-bit CPU with RAM, in EL1 with interrupts masked."""
    cpu = Cpu("arm64", "max")
    cpu.mem_map(RAM, RAM_SIZE)
    cpu.write("pstate", sysregs.EL1H_MASKED)
    return cpu
