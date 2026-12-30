import pytest
import unicorn
from programs import words
from unicorn import arm64_const as A

from bootbench.el3 import CP_SCR_EL3, SCR_NS, SCTLR_EL1, El3

LOAD = 0x1000
MIDR = 0x410FD042
PARK = 0x14000000  # b .


def finish(*code):
    """Run `code` at EL1 with `El3` beside it, to its last word, from x0-x7 of 7."""
    uc = unicorn.Uc(unicorn.UC_ARCH_ARM64, unicorn.UC_MODE_ARM)
    uc.ctl_set_cpu_model(A.UC_CPU_ARM64_MAX)
    uc.mem_map(LOAD, 0x1000)
    image = words(*code)
    uc.mem_write(LOAD, image)
    for n in range(8):
        uc.reg_write(A.UC_ARM64_REG_X0 + n, 7)
    el3 = El3(uc, MIDR)
    el3.install(LOAD, image, lambda address: el3.enter_el1())
    uc.hook_add(
        unicorn.UC_HOOK_INTR,
        lambda uc, intno, data: el3.access(uc.reg_read(A.UC_ARM64_REG_PC)),
    )
    uc.emu_start(LOAD, LOAD + len(image) - 4)
    return el3


def test_a_read_answers_what_was_written_and_0_before():
    el3 = finish(
        0xD2824681,  # mov x1, #0x1234
        0xD51ED041,  # msr tpidr_el3, x1
        0xD53ED042,  # mrs x2, tpidr_el3
        0xD53EC003,  # mrs x3, vbar_el3
        PARK,
    )
    assert [x(el3, 2), x(el3, 3)] == [0x1234, 0]
    assert el3.skipped.total() == 3


def test_a_reset_clears_the_registers():
    el3 = finish(
        0xD51ED041,  # msr tpidr_el3, x1
        PARK,
    )
    assert el3.registers
    el3.reset()
    assert not el3.registers


def test_a_return_to_el2_enters_at_el1_in_the_same_stack_mode(capsys):
    el3 = finish(
        0x100000A1,  # adr x1, .+0x14
        0xD51E4021,  # msr elr_el3, x1
        0xD2807921,  # mov x1, #0x3c9
        0xD51E4001,  # msr spsr_el3, x1
        0xD69F03E0,  # eret
        PARK,
    )
    assert el3.uc.reg_read(A.UC_ARM64_REG_PSTATE) & 0xF == 0b0101
    assert "EL2 is not modeled: entering at EL1, SPSR 0x3c5" in capsys.readouterr().out


def test_an_instruction_that_is_no_register_move_is_not_answered():
    el3 = finish(PARK)
    assert not el3.access(LOAD)


def test_bl31_reads_its_own_midr_and_el3_as_its_level():
    el3 = finish(
        0xD5384244,  # mrs x4, currentel
        0xD5380005,  # mrs x5, midr_el1
        PARK,
    )
    assert [x(el3, 4), x(el3, 5)] == [3 << 2, MIDR]


def test_scr_el3_reaches_the_cpu_too():
    el3 = finish(
        0xD2808021,  # mov x1, #0x401
        0xD51E1101,  # msr scr_el3, x1
        PARK,
    )
    assert el3.non_secure
    assert el3.uc.reg_read(A.UC_ARM64_REG_CP_REG, CP_SCR_EL3) & SCR_NS


def test_sctlr_el1_is_kept_apart_from_the_cpus():
    el3 = finish(
        0xD2A60006,  # mov x6, #0x30000000
        0xD5181006,  # msr sctlr_el1, x6
        0xD5381007,  # mrs x7, sctlr_el1
        PARK,
    )
    assert x(el3, 7) == 0x30000000
    assert el3.uc.reg_read(A.UC_ARM64_REG_CP_REG, SCTLR_EL1) != 0x30000000


@pytest.mark.parametrize(
    ("word", "n"),
    [
        (0xD51E403D, 29),  # msr elr_el3, x29
        (0xD51E403E, 30),  # msr elr_el3, x30
    ],
)
def test_the_return_address_can_come_from_any_register(word, n):
    movz = 0xD2801000 | n  # mov xN, #0x80
    assert finish(movz, word, PARK).elr == 0x80


def test_xzr_writes_0_and_takes_no_value():
    el3 = finish(
        0xD51ED041,  # msr tpidr_el3, x1
        0xD53ED05F,  # mrs xzr, tpidr_el3
        0xD51ED05F,  # msr tpidr_el3, xzr
        0xD53ED042,  # mrs x2, tpidr_el3
        PARK,
    )
    assert x(el3, 2) == 0


def x(el3, n):
    return el3.uc.reg_read(A.UC_ARM64_REG_X0 + n)
