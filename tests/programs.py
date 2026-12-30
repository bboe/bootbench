"""A CPU with a small program on it, and plain registers, for a test that needs them."""

import struct

import unicorn
import unicorn.arm_const as A


class Words:
    """A range of registers that each read as what was last written there."""

    def __init__(self, start, size):
        self.start, self.size, self.values = start, size, {}

    def read(self, offset, size):
        return self.values.get(offset, 0)

    def write(self, offset, size, value):
        self.values[offset] = value


def make_cpu(*code, at=0x1000):
    """A 32-bit Cortex-A7 with a page of memory at `at` that starts with ARM code."""
    uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM, cpu=A.UC_CPU_ARM_CORTEX_A7)
    uc.mem_map(at, 0x1000)
    uc.mem_write(at, words(*code))
    return uc


def words(*values):
    return struct.pack(f"<{len(values)}I", *values)
