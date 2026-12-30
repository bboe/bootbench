"""A 64-bit kernel's page tables, walked to find what a fault was and what an address holds.

Unicorn walks them itself for the code it runs. It reports a fault with neither
its address nor its status, and `mem_read` takes physical addresses only.
"""

import struct
from typing import NamedTuple

import unicorn
import unicorn.arm64_const as A

from ..sysregs import SYSREG, TCR_EL1

# Fault status codes, with the level in the low two bits.
TRANSLATION_FAULT, ACCESS_FLAG_FAULT, PERMISSION_FAULT = 0x4, 0x8, 0xC
# A descriptor's bit 0 says that it is valid, and bit 1 that it is a table or, at
# the last level, a page.
VALID, TABLE = 1, 2
# A descriptor's access flag, and its AP bits: read-only, and EL0 may access.
AF, AP_RDONLY, AP_EL0 = 1 << 10, 1 << 7, 1 << 6
LAST_LEVEL = 3
OUTPUT_ADDRESS = 0xFFFFFFFFF000


class Walk(NamedTuple):
    """How a walk ended: `address` is None when nothing maps the address looked up.

    A valid descriptor is given as found, so a caller can read its permissions.
    """

    address: int | None
    level: int
    descriptor: int


class Mmu:
    """The page tables TTBR0_EL1 and TTBR1_EL1 name, with the 4 KiB granule a kernel uses."""

    def __init__(self, uc: unicorn.Uc) -> None:
        self.uc = uc

    def allows(self, va: int, write: bool, el: int) -> bool:
        """Whether the page `va` is in allows a read, or a write, from `el`."""
        walk = self.walk(va)
        if walk.address is None or not walk.descriptor & AF:
            return False
        if write and walk.descriptor & AP_RDONLY:
            return False
        return el > 0 or bool(walk.descriptor & AP_EL0)

    def fault(self, va: int) -> int:
        """The fault status a walk of `va` ends in."""
        walk = self.walk(va)
        if walk.address is None:
            return TRANSLATION_FAULT | walk.level
        return (PERMISSION_FAULT if walk.descriptor & AF else ACCESS_FLAG_FAULT) | walk.level

    def physical(self, va: int) -> int:
        """The physical address of `va`, which the kernel must map."""
        if (address := self.walk(va).address) is None:
            raise LookupError(f"nothing maps {va:#x}")
        return address

    def walk(self, va: int) -> Walk:
        uc = self.uc
        tcr = uc.reg_read(SYSREG, TCR_EL1)
        upper = va >> 63
        size = tcr >> 16 & 0x3F if upper else tcr & 0x3F
        ttbr = uc.reg_read(A.UC_ARM64_REG_TTBR1_EL1 if upper else A.UC_ARM64_REG_TTBR0_EL1)
        bits = 64 - size
        level = 4 - (bits - 4) // 9
        table = ttbr & OUTPUT_ADDRESS
        while True:
            shift = 39 - 9 * level
            index = va >> shift & min(0x1FF, (1 << (bits - shift)) - 1)
            (descriptor,) = struct.unpack("<Q", uc.mem_read(table + 8 * index, 8))
            last = level == LAST_LEVEL
            if not descriptor & VALID or (last and not descriptor & TABLE):
                return Walk(None, level, descriptor)
            if not last and descriptor & TABLE:
                table, level = descriptor & OUTPUT_ADDRESS, level + 1
                continue
            within = (1 << shift) - 1
            return Walk(descriptor & OUTPUT_ADDRESS & ~within | va & within, level, descriptor)

    def word(self, va: int) -> int:
        """The instruction at `va`."""
        return int.from_bytes(self.uc.mem_read(self.physical(va), 4), "little")
