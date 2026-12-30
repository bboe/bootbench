import struct

from bootbench.kernel.sites import unmask_sites64

BASE = 0x40000000


def test_unmask_sites64_gives_the_address_past_each_instruction():
    # `msr daifclr, #2`, `msr daifset, #2`, `msr daif, x1`, `msr daifclr, #1`.
    image = struct.pack("<4I", 0xD50342FF, 0xD50342DF, 0xD51B4221, 0xD50341FF)
    assert unmask_sites64(image, BASE) == (BASE + 4, BASE + 12)
