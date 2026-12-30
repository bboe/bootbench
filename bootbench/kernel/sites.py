"""The instructions a kernel's run has to see, found by their encoding in the kernel's image.

They are the accesses to the virtual timer, which its model answers, and the
places that can unmask IRQs, where a pending one is taken. A word of data can
match too: its hook or exit is never reached, so it costs nothing.
"""

import re
import struct
from typing import NamedTuple

from .timer import TimerRegister

# The virtual timer's registers as an MRS or MSR hook names them, (op0, op1,
# crn, crm, op2).
TIMER_REGS: dict[tuple[int, int, int, int, int], TimerRegister] = {
    (3, 3, 14, 3, 1): "ctl",
    (3, 3, 14, 3, 0): "tval",
    (3, 3, 14, 3, 2): "cval",
    (3, 3, 14, 0, 2): "count",
}
# MSR with a register operand and op0 of 2, and the bit that makes it an MRS.
MSR, READS = 0xD5100000, 1 << 21
# The two instructions that can unmask I, as little-endian bytes: `msr daifclr,
# #imm` with I among the four bits of `imm`, in the second byte's low nibble, and
# `msr daif, xN`, with N in the first byte's low five bits.
UNMASK = re.compile(rb"\xff[\x42\x43\x46\x47\x4a\x4b\x4e\x4f]\x03\xd5|[\x20-\x3f]\x42\x1b\xd5")


class TimerSite64(NamedTuple):
    """The address of one MRS or MSR of the virtual timer."""

    address: int
    reads: bool


def timer_sites64(image: bytes, base: int) -> tuple[TimerSite64, ...]:
    """Each access to the virtual timer in a 64-bit kernel's `image` at `base`."""
    reads = {}
    for op0, op1, crn, crm, op2 in TIMER_REGS:
        word = MSR | (op0 - 2) << 19 | op1 << 16 | crn << 12 | crm << 8 | op2 << 5
        reads[word], reads[word | READS] = False, True
    return tuple(
        TimerSite64(base + 4 * i, reads[word & ~0x1F])
        for i, (word,) in enumerate(struct.iter_unpack("<I", image[: len(image) // 4 * 4]))
        if word & ~0x1F in reads
    )


def unmask_sites64(image: bytes, base: int) -> tuple[int, ...]:
    """The address past each instruction that can unmask I in a 64-bit kernel's `image` at `base`."""
    return tuple(base + m.end() for m in UNMASK.finditer(image) if m.start() % 4 == 0)
