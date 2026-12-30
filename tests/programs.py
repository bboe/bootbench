"""A CPU with a small program on it, for a test that needs one."""

import struct

import unicorn
import unicorn.arm_const as A


def make_cpu(*code, at=0x1000):
    """A 32-bit Cortex-A7 with a page of memory at `at` that starts with ARM code."""
    uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM, cpu=A.UC_CPU_ARM_CORTEX_A7)
    uc.mem_map(at, 0x1000)
    uc.mem_write(at, words(*code))
    return uc


def words(*values):
    return struct.pack(f"<{len(values)}I", *values)
