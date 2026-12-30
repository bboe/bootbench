import struct

from bootbench.kernel.sites import TimerSite64, timer_sites64, unmask_sites64

BASE = 0x40000000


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
