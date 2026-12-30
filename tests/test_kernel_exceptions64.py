import struct

import pytest
import unicorn
import unicorn.arm64_const as A
from kernel_machine import RAM, Tables64, make_cpu64

from bootbench import cpu
from bootbench.kernel.exceptions64 import (
    EC_BRK64,
    EC_DABT_LOWER,
    EC_IABT_LOWER,
    EC_SVC64,
    IL,
    SYNC_EL0,
    SYNC_EL1H,
    WNR,
    Exceptions64,
)
from bootbench.kernel.mmu import PERMISSION_FAULT, TRANSLATION_FAULT, Mmu
from bootbench.sysregs import (
    EL1H_MASKED,
    LOWER_AARCH32,
    PSTATE_I,
    SPSR_EL1,
    SYSREG,
    VBAR_EL1,
)

CODE, VECTORS, UNMAPPED = RAM + 0x1000, RAM + 0x2000, 0x7F00001000
KERNEL_STACK, USER_STACK = RAM + 0x5000, RAM + 0x6000
EL0T, AARCH32_USR = 0x0, 0x10
ERET = 0xD69F03E0


@pytest.fixture
def tables():
    return Tables64(make_cpu64().uc)


@pytest.fixture
def uc(tables):
    """A CPU whose code page EL0 may run, and whose MMU is on."""
    uc = tables.uc
    tables.map_page(CODE, CODE, Tables64.AF | Tables64.EL0 | Tables64.RO)
    tables.map_page(VECTORS, VECTORS)
    tables.turn_on()
    uc.reg_write(SYSREG, (*VBAR_EL1, VECTORS))
    uc.reg_write(A.UC_ARM64_REG_SP, KERNEL_STACK)
    uc.reg_write(A.UC_ARM64_REG_SP_EL0, USER_STACK)
    return uc


def run_to_vector(uc, words, offset, spsr=None):
    """Run `words` until the exception they take reaches the vector at `offset`.

    With `spsr`, the first is an `eret` to the one after it, in the state `spsr` gives.
    """
    exceptions = Exceptions64(uc, Mmu(uc))
    uc.hook_add(unicorn.UC_HOOK_INTR, lambda uc, intno, data: exceptions.deliver(intno))
    uc.hook_add(unicorn.UC_HOOK_INSN_INVALID, lambda uc, data: exceptions.deliver(cpu.EXCP_UDEF))
    uc.mem_write(CODE, struct.pack(f"<{len(words)}I", *words))
    if spsr is not None:
        uc.reg_write(A.UC_ARM64_REG_ELR_EL1, CODE + 4)
        uc.reg_write(SYSREG, (*SPSR_EL1, spsr))
    uc.emu_start(CODE, VECTORS + offset, count=10)
    assert uc.reg_read(A.UC_ARM64_REG_PC) == VECTORS + offset


def test_a_fetch_from_user_space_that_nothing_maps_is_a_prefetch_abort(uc):
    uc.reg_write(A.UC_ARM64_REG_X1, UNMAPPED)
    run_to_vector(uc, [ERET, 0xD61F0020], SYNC_EL0, EL0T)  # br x1
    esr = EC_IABT_LOWER << 26 | IL | TRANSLATION_FAULT | 1
    assert uc.reg_read(A.UC_ARM64_REG_ESR_EL1) == esr
    assert uc.reg_read(A.UC_ARM64_REG_FAR_EL1) == UNMAPPED


def test_a_store_nothing_maps_gives_its_address_and_status(uc):
    uc.reg_write(A.UC_ARM64_REG_X1, UNMAPPED + 0x18)
    run_to_vector(uc, [0xF9000020], SYNC_EL1H)  # str x0, [x1]
    esr = EC_DABT_LOWER + 1 << 26 | IL | WNR | TRANSLATION_FAULT | 1
    assert uc.reg_read(A.UC_ARM64_REG_ESR_EL1) == esr
    assert uc.reg_read(A.UC_ARM64_REG_FAR_EL1) == UNMAPPED + 0x18
    assert uc.reg_read(A.UC_ARM64_REG_ELR_EL1) == CODE


def test_a_store_that_crosses_a_page_faults_in_the_next_one(uc, tables):
    tables.map_page(UNMAPPED - 0x1000, RAM + 0x7000)
    uc.reg_write(A.UC_ARM64_REG_X1, UNMAPPED - 8)
    run_to_vector(uc, [0xA9000820], SYNC_EL1H)  # stp x0, x2, [x1]
    assert uc.reg_read(A.UC_ARM64_REG_FAR_EL1) == UNMAPPED


def test_a_user_load_from_a_kernel_page_is_a_permission_fault(uc):
    uc.reg_write(A.UC_ARM64_REG_X1, VECTORS)
    run_to_vector(uc, [ERET, 0xF9400020], SYNC_EL0, EL0T)  # ldr x0, [x1]
    esr = EC_DABT_LOWER << 26 | IL | PERMISSION_FAULT | 3
    assert uc.reg_read(A.UC_ARM64_REG_ESR_EL1) == esr


def test_brk_is_taken_at_its_own_address(uc):
    run_to_vector(uc, [0xD4200060], SYNC_EL1H)  # brk #3
    assert uc.reg_read(A.UC_ARM64_REG_ESR_EL1) == EC_BRK64 << 26 | IL | 3
    assert uc.reg_read(A.UC_ARM64_REG_ELR_EL1) == CODE


def test_irq_from_aarch32_user_space_enters_the_lower_aarch32_vector(uc):
    exceptions = Exceptions64(uc, Mmu(uc))
    uc.mem_write(CODE, struct.pack("<2I", ERET, 0xE320F000))  # then an ARM `nop`
    uc.reg_write(A.UC_ARM64_REG_ELR_EL1, CODE + 4)
    uc.reg_write(SYSREG, (*SPSR_EL1, AARCH32_USR))
    uc.emu_start(CODE, 0, count=2)
    assert not exceptions.masked()
    exceptions.take_irq()
    assert uc.reg_read(A.UC_ARM64_REG_PC) == VECTORS + LOWER_AARCH32 + 0x80
    assert uc.reg_read(A.UC_ARM64_REG_ELR_EL1) == CODE + 8
    assert exceptions.masked()


def test_irq_masks_interrupts_and_keeps_the_state_it_came_from(uc):
    pstate = EL1H_MASKED & ~PSTATE_I
    uc.reg_write(A.UC_ARM64_REG_PSTATE, pstate)
    uc.reg_write(A.UC_ARM64_REG_PC, CODE)
    exceptions = Exceptions64(uc, Mmu(uc))
    exceptions.take_irq()
    assert exceptions.pc() == VECTORS + SYNC_EL1H + 0x80
    assert exceptions.masked()
    assert uc.reg_read(SYSREG, SPSR_EL1) == pstate
    assert uc.reg_read(A.UC_ARM64_REG_ELR_EL1) == CODE


def test_smc_is_left_to_the_machine(uc):
    assert not Exceptions64(uc, Mmu(uc)).deliver(cpu.EXCP_SMC)


def test_svc_from_user_space_switches_to_the_kernels_stack(uc):
    run_to_vector(uc, [ERET, 0xD40000A1], SYNC_EL0, EL0T)  # svc #5
    assert uc.reg_read(A.UC_ARM64_REG_ESR_EL1) == EC_SVC64 << 26 | IL | 5
    assert uc.reg_read(A.UC_ARM64_REG_ELR_EL1) == CODE + 8
    assert uc.reg_read(A.UC_ARM64_REG_SP) == KERNEL_STACK
    assert uc.reg_read(A.UC_ARM64_REG_SP_EL0) == USER_STACK


def test_undefined_instruction_has_the_unknown_class(uc):
    run_to_vector(uc, [0x00000000], SYNC_EL1H)  # udf #0
    assert uc.reg_read(A.UC_ARM64_REG_ESR_EL1) == IL
    assert uc.reg_read(A.UC_ARM64_REG_ELR_EL1) == CODE
