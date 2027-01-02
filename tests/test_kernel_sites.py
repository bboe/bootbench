import struct

import pytest
import unicorn.arm_const as A

from bootbench.kernel.sites import (
    TimerSite32,
    TimerSite64,
    sites32,
    timer_sites64,
    unmask_sites64,
    unmasks32,
)

BASE = 0x40000000
EACH_WORD = pytest.mark.parametrize(
    ("word", "expected"),
    [
        (0xE321F013, True),  # msr cpsr_c, #0x13
        (0xE321F093, False),  # msr cpsr_c, #0x93, which sets I
        (0xE121F000, True),  # msr cpsr_c, r0
        (0xE16FF000, False),  # msr spsr_cxsf, r0
        (0xF1080080, True),  # cpsie i
        (0xF10A0093, True),  # cpsie i, #0x13
        (0xF1080040, False),  # cpsie f
        (0xF10C0080, False),  # cpsid i
        (0xE128F000, False),  # msr cpsr_f, r0
        (0xE129F00E, True),  # msr cpsr_fc, lr
    ],
)


def test_sites32_gives_each_timer_access_and_the_address_past_each_unmask():
    image = struct.pack(
        "<4I",
        0xEE0ECF33,  # mcr p15, 0, r12, c14, c3, 1
        0xE320F003,  # wfi
        0xE321F013,  # msr cpsr_c, #0x13
        0xEC5E8F1E,  # mrrc p15, 1, r8, lr, c14
    )
    timer, unmasks = sites32(image, BASE)
    r8, r12 = A.UC_ARM_REG_R0 + 8, A.UC_ARM_REG_R0 + 12
    assert timer == {
        BASE: TimerSite32("ctl", high=None, low=r12, reads=False),
        BASE + 12: TimerSite32("count", high=A.UC_ARM_REG_LR, low=r8, reads=True),
    }
    assert unmasks == (BASE + 12,)


@EACH_WORD
def test_sites32_looks_for_all_that_can_clear_the_irq_mask(word, expected):
    _, unmasks = sites32(struct.pack("<I", word), BASE)
    assert unmasks == ((BASE + 4,) if expected else ())


def test_timer_sites64_finds_each_access_and_its_direction():
    # `mrs x3, cntvct_el0`, `msr cntv_ctl_el0, x0`, then `mrs x1, sp_el0`.
    image = struct.pack("<3I", 0xD53BE043, 0xD51BE320, 0xD5384101)
    assert timer_sites64(image, BASE) == (
        TimerSite64(BASE, reads=True),
        TimerSite64(BASE + 4, reads=False),
    )


def test_unmask_sites64_gives_the_address_past_each_instruction():
    # `msr daifclr, #2`, `msr daifset, #2`, `msr daif, x1`, `msr daifclr, #1`.
    image = struct.pack("<4I", 0xD50342FF, 0xD50342DF, 0xD51B4221, 0xD50341FF)
    assert unmask_sites64(image, BASE) == (BASE + 4, BASE + 12)


@EACH_WORD
def test_unmasks32_knows_what_can_clear_the_irq_mask(word, expected):
    assert unmasks32(word) is expected
