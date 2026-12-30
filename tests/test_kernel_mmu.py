import pytest
from kernel_machine import HIGH64, RAM, Tables64, make_cpu64

from bootbench.kernel.mmu import (
    ACCESS_FLAG_FAULT,
    PERMISSION_FAULT,
    TRANSLATION_FAULT,
    Mmu,
)

VA = 0x7F00001000


@pytest.fixture
def tables():
    return Tables64(make_cpu64().uc)


def test_a_block_maps_the_bits_below_its_shift(tables):
    tables.map_gigabyte(HIGH64, RAM)
    walk = Mmu(tables.uc).walk(HIGH64 + 0x12345)
    assert walk[:2] == (RAM + 0x12345, 1)


def test_a_page_is_found_at_the_last_level(tables):
    tables.map_page(VA, RAM + 0x3000)
    assert Mmu(tables.uc).walk(VA + 0x18)[:2] == (RAM + 0x3018, 3)


@pytest.mark.parametrize(
    ("flags", "write", "el", "allowed"),
    [
        (Tables64.AF, True, 1, True),
        (Tables64.AF, False, 0, False),
        (Tables64.AF | Tables64.EL0, True, 0, True),
        (Tables64.AF | Tables64.EL0 | Tables64.RO, True, 0, False),
        (Tables64.AF | Tables64.EL0 | Tables64.RO, False, 0, True),
        (Tables64.EL0, False, 0, False),
    ],
)
def test_allows_follows_the_page_permissions(tables, flags, write, el, allowed):
    tables.map_page(VA, RAM, flags)
    assert Mmu(tables.uc).allows(VA, write, el) is allowed


def test_fault_gives_the_level_a_translation_stops_at(tables):
    tables.map_page(VA, RAM)
    mmu = Mmu(tables.uc)
    assert mmu.fault(VA + 0x1000) == TRANSLATION_FAULT | 3
    assert mmu.fault(VA + 0x200000) == TRANSLATION_FAULT | 2
    assert mmu.fault(0x1000) == TRANSLATION_FAULT | 1


def test_fault_tells_a_permission_from_a_clear_access_flag(tables):
    tables.map_page(VA, RAM, Tables64.AF | Tables64.RO)
    tables.map_page(VA + 0x1000, RAM, 0)
    mmu = Mmu(tables.uc)
    assert mmu.fault(VA) == PERMISSION_FAULT | 3
    assert mmu.fault(VA + 0x1000) == ACCESS_FLAG_FAULT | 3


def test_word_at_an_address_nothing_maps_is_an_error(tables):
    with pytest.raises(LookupError):
        Mmu(tables.uc).word(VA)


def test_word_reads_through_the_tables(tables):
    tables.map_page(VA, RAM + 0x3000)
    tables.uc.mem_write(RAM + 0x3004, b"\x1f\x20\x03\xd5")
    assert Mmu(tables.uc).word(VA + 4) == 0xD503201F
