import pytest
import unicorn

from bootbench import ram

DRAM = (0x40000000, 0x100000)
SRAM = (0x100000, 0x10000)


@pytest.fixture
def below():
    return cpu()


def cpu(below=None, dram=DRAM):
    uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
    ram.map_ram(uc, *dram, below)
    uc.mem_map(*SRAM)
    return uc


def test_a_cpu_keeps_each_region_it_maps(below):
    ram.map_ram(below, 0x80000000, 0x1000000)
    below.mem_write(DRAM[0], b"left")
    below.mem_write(0x80000000, b"bank")
    uc = cpu(below)
    ram.map_ram(uc, 0x80000000, 0x1000000, below)
    assert uc.mem_read(DRAM[0], 4) == b"left"
    assert uc.mem_read(0x80000000, 4) == b"bank"


def test_copy_leaves_out_what_only_one_maps(below):
    below.mem_map(0x200000, 0x2000)
    below.mem_write(0x200000, b"left")
    uc = cpu()
    uc.mem_map(0x200000, 0x1000)
    ram.copy(below, uc, [(0x200000, 0x2000), (0x300000, 0x1000)])
    assert uc.mem_read(0x200000, 4) == b"left"


def test_copy_replaces_what_was_there_with_zeros(below):
    uc = cpu()
    uc.mem_write(SRAM[0], b"old")
    ram.copy(below, uc, [SRAM])
    assert uc.mem_read(SRAM[0], 3) == bytes(3)


def test_copy_takes_dram_the_two_do_not_share(below):
    below.mem_write(DRAM[0] + 0x80000, b"left")
    uc = cpu()
    ram.copy(below, uc, [DRAM])
    assert uc.mem_read(DRAM[0] + 0x80000, 4) == b"left"


def test_copy_takes_each_region_the_two_map(below):
    below.mem_write(SRAM[0], b"left")
    below.mem_map(0x200000, 0x1000)
    below.mem_write(0x200000, b"past the regions")
    uc = cpu()
    ram.copy(below, uc, [SRAM])
    assert uc.mem_read(SRAM[0], 4) == b"left"


def test_ram_of_another_size_is_not_shared(below):
    uc = cpu(below, (DRAM[0], 2 * DRAM[1]))
    below.mem_write(DRAM[0], b"mine")
    assert uc.mem_read(DRAM[0], 4) == bytes(4)


def test_shared_ram_outlives_the_cpu_that_mapped_it(below):
    below.mem_write(DRAM[0], b"left")
    uc = cpu(below)
    del below
    assert uc.mem_read(DRAM[0], 4) == b"left"


def test_two_stages_share_dram(below):
    uc = cpu(below)
    uc.mem_write(DRAM[0], b"up")
    assert below.mem_read(DRAM[0], 2) == b"up"
    ram.copy(below, uc, [DRAM])  # nothing to do, and nothing lost
    assert uc.mem_read(DRAM[0], 2) == b"up"
