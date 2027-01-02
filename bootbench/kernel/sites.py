"""The instructions a kernel's run has to see, found by their encoding in the kernel's image.

They are the accesses to the virtual timer, which its model answers, and the
places that can unmask IRQs, where a pending one is taken. A word of data can
match too: its hook or exit is never reached, so it costs nothing.
"""

import re
import struct
from typing import NamedTuple

from ..cpu import register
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
# The ARM instructions that can unmask IRQs, each as a word and the mask that gives it:
# `msr cpsr, rN` with the control field among those written, `msr cpsr_c, #imm` that
# leaves I clear, and `cpsie` with I among its bits.
UNMASK_OPS = ((0xE121F000, 0xFFF1FFF0), (0xE321F000, 0xFFFFFF80), (0xF1080080, 0xFFFDFEA0))


class TimerOp(NamedTuple):
    """An ARM instruction that reaches the virtual timer, with the condition field always."""

    word: int
    mask: int
    register: TimerRegister
    reads: bool
    # Whether it moves 64 bits: Rt is bits 15:12, and Rt2 of a 64-bit move bits 19:16.
    wide: bool


# `mcr` and `mrc p15, 0, rt, c14, c3, 1` are CNTV_CTL, `c14, c3, 0` CNTV_TVAL;
# `mcrr` and `mrrc p15, 3, rt, rt2, c14` CNTV_CVAL, and `mrrc p15, 1, rt, rt2, c14`
# CNTVCT.
TIMER_OPS = (
    TimerOp(0xEE0E0F33, 0xFFFF0FFF, "ctl", reads=False, wide=False),
    TimerOp(0xEE1E0F33, 0xFFFF0FFF, "ctl", reads=True, wide=False),
    TimerOp(0xEE0E0F13, 0xFFFF0FFF, "tval", reads=False, wide=False),
    TimerOp(0xEE1E0F13, 0xFFFF0FFF, "tval", reads=True, wide=False),
    TimerOp(0xEC400F3E, 0xFFF00FFF, "cval", reads=False, wide=True),
    TimerOp(0xEC500F3E, 0xFFF00FFF, "cval", reads=True, wide=True),
    TimerOp(0xEC500F1E, 0xFFF00FFF, "count", reads=True, wide=True),
)


class TimerSite32(NamedTuple):
    """One access to the virtual timer, and the CPU registers it moves: `high` for a 64-bit one."""

    register: TimerRegister
    reads: bool
    low: int
    high: int | None


class TimerSite64(NamedTuple):
    """The address of one MRS or MSR of the virtual timer."""

    address: int
    reads: bool


def _words(word: int, mask: int) -> list[int]:
    """Every word that `mask` cuts to `word`."""
    words = [word]
    for bit in range(32):
        if not mask >> bit & 1:
            words += [each | 1 << bit for each in words]
    return words


# Every word that `sites32` looks for. A kernel has millions of words, and a look in a set
# is ten times as fast as a test of each word against each mask.
WORDS32 = frozenset(
    word
    for op, mask in (*UNMASK_OPS, *((op.word, op.mask) for op in TIMER_OPS))
    for word in _words(op, mask)
)


def sites32(image: bytes, base: int) -> tuple[dict[int, TimerSite32], tuple[int, ...]]:
    """What a 32-bit kernel's `image` at `base` holds, by address.

    Return each access to the virtual timer, and the address past each instruction
    that can unmask IRQs.
    """
    timer: dict[int, TimerSite32] = {}
    unmasks: list[int] = []
    for i, (word,) in enumerate(struct.iter_unpack("<I", image[: len(image) // 4 * 4])):
        if word not in WORDS32:
            continue
        at = base + 4 * i
        if unmasks32(word):
            unmasks.append(at + 4)
            continue
        for op in TIMER_OPS:
            if word & op.mask == op.word:
                low = register(word >> 12 & 0xF)
                high = register(word >> 16 & 0xF) if op.wide else None
                timer[at] = TimerSite32(op.register, op.reads, low, high)
    return timer, tuple(unmasks)


def timer_sites64(image: bytes, base: int) -> tuple[TimerSite64, ...]:
    """Each access to the virtual timer in a 64-bit kernel's `image` at `base`."""
    reads: dict[int, bool] = {}
    for op0, op1, crn, crm, op2 in TIMER_REGS:
        word = MSR | (op0 - 2) << 19 | op1 << 16 | crn << 12 | crm << 8 | op2 << 5
        for rt in range(32):
            reads[word | rt], reads[word | rt | READS] = False, True
    return tuple(
        TimerSite64(base + 4 * i, reads[word])
        for i, (word,) in enumerate(struct.iter_unpack("<I", image[: len(image) // 4 * 4]))
        if word in reads
    )


def unmask_sites64(image: bytes, base: int) -> tuple[int, ...]:
    """The address past each instruction that can unmask I in a 64-bit kernel's `image` at `base`."""
    return tuple(base + m.end() for m in UNMASK.finditer(image) if m.start() % 4 == 0)


def unmasks32(word: int) -> bool:
    """Whether an ARM instruction can unmask IRQs."""
    return any(word & mask == op for op, mask in UNMASK_OPS)
