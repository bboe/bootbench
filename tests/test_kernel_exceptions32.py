import struct

import pytest
import unicorn
import unicorn.arm_const as A
from kernel_machine import RAM, make_cpu32

from bootbench import cpu
from bootbench.cp15 import CP15, DFAR, DFSR, IFAR, IFSR, SCTLR, SCTLR_M, SCTLR_V, VBAR
from bootbench.kernel.exceptions32 import (
    ABT,
    DEBUG_EVENT,
    IRQ,
    MODE,
    SVC,
    TRANSLATION_SECTION,
    UND,
    USR,
    Exceptions32,
)

CODE, VECTORS, UNMAPPED = RAM + 0x1000, RAM + 0x2000, 0x50000120


@pytest.fixture
def uc():
    """A CPU in user mode, with its MMU on."""
    uc = make_cpu32().uc
    uc.reg_write(CP15, (*SCTLR, uc.reg_read(CP15, SCTLR) | SCTLR_M))
    uc.reg_write(CP15, (*VBAR, VECTORS))
    uc.reg_write(A.UC_ARM_REG_CPSR, USR)
    return uc


def run_to_vector(uc, word, offset):
    """Run the instruction `word` until the exception it takes reaches the vector at `offset`."""
    exceptions = Exceptions32(uc)
    uc.hook_add(unicorn.UC_HOOK_INTR, lambda uc, intno, data: exceptions.deliver(intno))
    uc.hook_add(unicorn.UC_HOOK_INSN_INVALID, lambda uc, data: exceptions.deliver(cpu.EXCP_UDEF))
    uc.mem_write(CODE, struct.pack("<I", word))
    uc.emu_start(CODE, VECTORS + offset, count=10)
    assert uc.reg_read(A.UC_ARM_REG_PC) == VECTORS + offset


def test_bkpt_is_a_prefetch_abort_with_a_debug_events_status(uc):
    run_to_vector(uc, 0xE1200071, 0x0C)  # bkpt #1
    assert uc.reg_read(CP15, IFSR) == DEBUG_EVENT
    assert uc.reg_read(CP15, IFAR) == CODE


def test_data_abort_gives_its_address_and_status(uc):
    uc.reg_write(A.UC_ARM_REG_R1, UNMAPPED)
    run_to_vector(uc, 0xE5910000, 0x10)  # ldr r0, [r1]
    assert uc.reg_read(CP15, DFAR) == UNMAPPED
    assert uc.reg_read(CP15, DFSR) & 0xF == TRANSLATION_SECTION
    assert uc.reg_read(A.UC_ARM_REG_CPSR) & MODE == ABT
    assert uc.reg_read(A.UC_ARM_REG_LR) == CODE + 8


def test_irq_banks_the_state_it_came_from(uc):
    uc.reg_write(A.UC_ARM_REG_PC, CODE)
    exceptions = Exceptions32(uc)
    assert not exceptions.masked()
    exceptions.take_irq()
    assert exceptions.pc() == VECTORS + 0x18
    assert exceptions.masked()
    assert uc.reg_read(A.UC_ARM_REG_CPSR) & MODE == IRQ
    assert uc.reg_read(A.UC_ARM_REG_SPSR) == USR
    assert uc.reg_read(A.UC_ARM_REG_LR) == CODE + 4


def test_prefetch_abort_gives_the_address_that_was_fetched(uc):
    uc.reg_write(A.UC_ARM_REG_R1, UNMAPPED)
    run_to_vector(uc, 0xE12FFF11, 0x0C)  # bx r1
    assert uc.reg_read(CP15, IFAR) == UNMAPPED
    assert uc.reg_read(CP15, IFSR) & 0xF == TRANSLATION_SECTION
    assert uc.reg_read(A.UC_ARM_REG_LR) == UNMAPPED + 4


def test_smc_is_left_to_the_kernel(uc):
    assert not Exceptions32(uc).deliver(cpu.EXCP_SMC)


def test_svc_returns_past_the_instruction(uc):
    run_to_vector(uc, 0xEF000000, 0x08)  # svc #0
    assert uc.reg_read(A.UC_ARM_REG_CPSR) & MODE == SVC
    assert uc.reg_read(A.UC_ARM_REG_LR) == CODE + 4


def test_undefined_instruction_from_thumb_returns_past_two_bytes(uc):
    uc.reg_write(A.UC_ARM_REG_CPSR, USR | cpu.THUMB)
    uc.reg_write(A.UC_ARM_REG_PC, CODE | 1)
    Exceptions32(uc).deliver(cpu.EXCP_UDEF)
    assert uc.reg_read(A.UC_ARM_REG_CPSR) & (MODE | cpu.THUMB) == UND
    assert uc.reg_read(A.UC_ARM_REG_LR) == CODE + 2


def test_vectors_are_high_when_the_kernel_asks_for_them_there(uc):
    uc.reg_write(CP15, (*SCTLR, uc.reg_read(CP15, SCTLR) | SCTLR_V))
    assert Exceptions32(uc).vectors() == 0xFFFF0000
