import unicorn
from programs import Words

from bootbench.window import map_window

BASE = 0x10000000


def test_a_cpu_goes_through_the_window():
    uc, window = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM), Words(BASE, 0x10000)
    map_window(uc, window)
    window.values[4] = 0xCAFE
    assert int.from_bytes(uc.mem_read(BASE + 4, 4), "little") == 0xCAFE
    uc.mem_write(BASE + 8, (0x55).to_bytes(4, "little"))
    assert window.values[8] == 0x55
