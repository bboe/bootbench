import struct

import pytest
import unicorn
import unicorn.arm_const as A
from programs import make_cpu, words

from bootbench import cpu
from bootbench.emulator import Cpu

R0, R1, R2, R5 = (A.UC_ARM_REG_R0 + n for n in (0, 1, 2, 5))


def test_a_warm_reset_request_can_come_from_lr():
    # mov lr, #1; mcr p15, 0, lr, c12, c0, 2
    uc = make_cpu(0xE3A0E001, 0xEE0CEF50)
    reset = cpu.WarmReset()
    uc.hook_add(unicorn.UC_HOOK_INSN_INVALID, reset.on_invalid)
    uc.emu_start(0x1000, 0x1008)
    assert reset.rmr == cpu.AA64


def test_a_warm_reset_stops_at_a_wfi_that_ran_before():
    cpu = Cpu("arm", features=["rmr"])
    cpu.mem_map(0x1000, 0x1000)
    cpu.mem_write(0x1000, words(0xEE0C0F50, 0xE320F003))  # mcr p15, 0, r0, c12, c0, 2; wfi
    cpu.run(0x1004)
    assert cpu.warm_reset.regs is None
    cpu.write("r0", 3)
    cpu.run(0x1000)
    assert cpu.warm_reset.regs[0] == 3


def test_a_warm_reset_stops_at_the_wfi_after_rr_is_set(capsys):
    # mov r0, #3; mcr p15, 0, r0, c12, c0, 2; mrc p15, 0, r1, c12, c0, 2; wfi; mov r5, #1
    uc = make_cpu(0xE3A00003, 0xEE0C0F50, 0xEE1C1F50, 0xE320F003, 0xE3A05001)
    reset = cpu.WarmReset()
    uc.hook_add(unicorn.UC_HOOK_INSN_INVALID, reset.on_invalid)
    uc.emu_start(0x1000, 0x1014)
    assert reset.rmr == cpu.AA64 | cpu.RR
    assert reset.regs[:2] == [3, 3]
    assert uc.reg_read(R5) == 0
    assert capsys.readouterr().out == "warm reset at the wfi at 0x100c\n"


def test_arm_regs_reads_from_r0():
    uc = make_cpu()
    uc.reg_write(R1, 7)
    assert cpu.arm_regs(uc, 3) == [0, 7, 0]


def test_map_page_maps_the_page_an_access_reached(capsys):
    uc = make_cpu()
    assert cpu.map_page(uc, unicorn.UC_MEM_READ_UNMAPPED, 0x51234, 4, 0x1000, "a test")
    assert uc.mem_read(0x50000, 4) == bytes(4)
    out = capsys.readouterr().out.splitlines()
    assert out[1] == "mapped 0x50000-0x5ffff for a test: it reads 0"


def test_map_page_refuses_a_fetch_and_what_is_not_allowed():
    uc = make_cpu()
    fetch, read = unicorn.UC_MEM_FETCH_UNMAPPED, unicorn.UC_MEM_READ_UNMAPPED
    assert not cpu.map_page(uc, fetch, 0x50000, 4, 0x1000, "a test")
    assert not cpu.map_page(uc, read, 0x50000, 4, 0x1000, "a test", allowed=False)


def test_the_gic_cpu_interface_leaves_other_invalid_instructions():
    uc = make_cpu(0xEC510F1F)  # mrrc p15, #1, r0, r1, c15
    cpu.gicv3_cpu_interface(uc)
    with pytest.raises(unicorn.UcError):
        uc.emu_start(0x1000, 0x1004)


def test_the_gic_cpu_interface_reads_back_what_was_written():
    # mov r0, #0xf0; mcr p15, 0, r0, c4, c6, 0; mrc p15, 0, r1, c4, c6, 0;
    # mrc p15, 0, r2, c12, c12, 7
    uc = make_cpu(0xE3A000F0, 0xEE040F16, 0xEE141F16, 0xEE1C2FFC)
    uc.reg_write(R2, 5)
    cpu.gicv3_cpu_interface(uc)
    uc.emu_start(0x1000, 0x1010)
    assert (uc.reg_read(R1), uc.reg_read(R2)) == (0xF0, 0)


def test_the_gic_cpu_interface_reads_into_lr():
    uc = make_cpu(0xEE14EF16)  # mrc p15, 0, lr, c4, c6, 0
    uc.reg_write(A.UC_ARM_REG_LR, 5)
    cpu.gicv3_cpu_interface(uc)
    uc.emu_start(0x1000, 0x1004)
    assert uc.reg_read(A.UC_ARM_REG_LR) == 0


@pytest.mark.parametrize(
    ("feature", "word"),
    [
        ("gicv3", 0xEE141F16),  # mrc p15, 0, r1, c4, c6, 0
        ("rmr", 0xEE1C1F50),  # mrc p15, 0, r1, c12, c0, 2
        ("wide-moves", 0xEC510F1F),  # mrrc p15, #1, r0, r1, c15
    ],
)
def test_what_a_core_lacks_is_answered_in_thumb(feature, word):
    core = Cpu("arm", features=[feature])
    core.mem_map(0x1000, 0x1000)
    # The register move, then: movs r5, #1
    core.mem_write(0x1000, struct.pack("<3H", word >> 16, word & 0xFFFF, 0x2501))
    core.write("r1", 9)
    assert core.run(0x1001, 0x1006).reached
    assert (core.read("r1"), core.read("r5")) == (0, 1)


def test_wide_moves_read_zero_and_are_counted(capsys):
    # mrrc p15, #1, r0, r1, c15; mcrr p15, #1, r0, r1, c15
    uc = make_cpu(0xEC510F1F, 0xEC410F1F)
    uc.reg_write(R0, 5)
    uc.reg_write(R1, 6)
    moves = cpu.WideMoves()
    uc.hook_add(unicorn.UC_HOOK_INSN_INVALID, moves.on_invalid)
    uc.emu_start(0x1000, 0x1008)
    assert cpu.arm_regs(uc, 2) == [0, 0]
    moves.report()
    said = "coprocessor moves skipped: {'0x1000': 1, '0x1004': 1}\n"
    assert capsys.readouterr().out == said
