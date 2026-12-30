import struct

import pytest
import unicorn.arm_const as A
from kernel_machine import (
    GICC,
    GICD,
    HIGH32,
    MMIO,
    RAM,
    RESET,
    TABLES,
    TIMER_IRQ,
    TREE,
    Board,
    make_cpu32,
    make_tree,
)

from bootbench import cpu
from bootbench.cp15 import CP15, SCTLR, SCTLR_M, VBAR
from bootbench.kernel import image as images
from bootbench.kernel.arm32 import mapped_sections
from bootbench.kernel.exceptions32 import ABT, FIQ, IRQ, SVC, UND, USR

ENTRY, VECTORS, IRQ_VECTOR = RAM + 0x8000, 0x100, 0x118
IRQ_HANDLER = (
    0xE591900C,  # ldr r9, [r1, #0xc]: acknowledge
    0xEE1EAF33,  # mrc p15, 0, r10, c14, c3, 1: CNTV_CTL
    0xEC5C8F1E,  # mrrc p15, 1, r8, r12, c14: CNTVCT
    0xE5819010,  # str r9, [r1, #0x10]: end of interrupt
    0xE582C000,  # str r12, [r2]: the board's reset
    0xEAFFFFFE,  # b .
)
# r0 is the distributor, r1 the CPU interface, r2 the reset and r6 the vectors.
MAPPED = (
    0xEE0C6F10,  # mcr p15, 0, r6, c12, c0, 0: VBAR
    0xE3A0C302,  # mov r12, #0x8000000
    0xE580C100,  # str r12, [r0, #0x100]: enable interrupt 27
    0xE3A0C064,  # mov r12, #100
    0xEE0ECF13,  # mcr p15, 0, r12, c14, c3, 0: CNTV_TVAL
    0xE3A0C001,  # mov r12, #1
    0xEE0ECF33,  # mcr p15, 0, r12, c14, c3, 1: CNTV_CTL
    0xE320F003,  # wfi
    0xE321F013,  # msr cpsr_c, #0x13: unmask IRQs
    0xEAFFFFFE,  # b .
)
# r4 is the first-level table, and r5 the virtual address of what follows.
PAGING = (
    0xEE024F10,  # mcr p15, 0, r4, c2, c0, 0: TTBR0
    0xE3E0C000,  # mvn r12, #0
    0xEE03CF10,  # mcr p15, 0, r12, c3, c0, 0: DACR
    0xEE11CF10,  # mrc p15, 0, r12, c1, c0, 0: SCTLR
    0xE38CC001,  # orr r12, r12, #1
    0xEE01CF10,  # mcr p15, 0, r12, c1, c0, 0
    0xE12FFF15,  # bx r5
)
SVC_MASKED = SVC | cpu.CPSR_I
VIRTUAL = HIGH32 + 0x8000
# r8 is the entry point. The zImage "decompresses" a kernel of one instruction, its
# second word, over its first, and clears its own magic.
ZIMAGE = (
    0xEA000000,  # b +8
    0xEA000008,  # b +0x28, from the entry point: the kernel's first instruction
    0xE3A0C000,  # mov r12, #0
    0xE588C024,  # str r12, [r8, #0x24]
    0xE598C004,  # ldr r12, [r8, #4]
    0xE588C000,  # str r12, [r8]
    0xEAFFFFF8,  # b the entry point
    0xE320F000,  # nop
    0xE320F000,  # nop
    images.ZIMAGE_MAGIC,
)
MAPPED_AT = 4 * len(ZIMAGE + PAGING)


@pytest.fixture
def calls():
    return []


@pytest.fixture
def kernel(calls):
    """A kernel as a bootloader leaves it, whose SMCs `calls` takes; each answers 1, 2, 3, 4."""
    cpu32 = make_cpu32()
    uc = cpu32.uc
    words = ZIMAGE + PAGING + MAPPED
    uc.mem_write(ENTRY, struct.pack(f"<{len(words)}I", *words))
    uc.mem_write(ENTRY + IRQ_VECTOR, struct.pack(f"<{len(IRQ_HANDLER)}I", *IRQ_HANDLER))
    uc.mem_write(TREE, make_tree())
    values = {
        0: GICD,
        1: GICC,
        2: RESET,
        4: TABLES,
        5: VIRTUAL + MAPPED_AT,
        6: VIRTUAL + VECTORS,
        8: ENTRY,
    }
    for n, value in values.items():
        uc.reg_write(A.UC_ARM_REG_R0 + n, value)
    uc.reg_write(A.UC_ARM_REG_CPSR, SVC_MASKED)

    def smc(pc, cpsr, regs):
        calls.append((pc, cpsr, regs))
        return [1, 2, 3, 4]

    return model(cpu32, smc)


def model(cpu32, smc=lambda *_: None):
    board = Board(cpu32)
    return cpu32.kernel32(TREE, ENTRY, attach=board.attach, smc=smc, wire=board.wire)


def test_a_kernel_no_section_maps_elsewhere_is_not_followed(kernel):
    kernel.uc.mem_write(TABLES + (HIGH32 >> 20) * 4, bytes(4))
    assert mapped_sections(kernel.uc, ENTRY) is None


def test_a_page_the_kernel_reaches_outside_every_window_reads_zero(kernel):
    # `ldr r0, [r1]`, where nothing is mapped.
    kernel.uc.mem_write(ENTRY, struct.pack("<I", 0xE5910000))
    kernel.uc.reg_write(A.UC_ARM_REG_R1, MMIO - 0x1000)
    kernel.uc.emu_start(ENTRY, ENTRY + 4)
    assert kernel.uc.reg_read(A.UC_ARM_REG_R0) == 0


def test_a_report_says_where_the_kernel_ended(kernel, capsys):
    kernel.uc.reg_write(A.UC_ARM_REG_PC, ENTRY)
    kernel.irqs = 3
    kernel.report()
    assert capsys.readouterr().out.splitlines()[-2:] == [
        f"pc={ENTRY:#x} lr=0x0 cpsr={SVC_MASKED:#x}",
        "KERNEL| 3 interrupts taken",
    ]


def test_a_timer_interrupt_is_taken_where_the_kernel_unmasks_it(kernel, capsys):
    kernel.run(ENTRY, seconds=5)
    out = capsys.readouterr().out
    assert kernel.reset
    assert kernel.irqs == 1
    # What the acknowledge read, and the control register with the timer due.
    assert kernel.uc.reg_read(A.UC_ARM_REG_R0 + 9) == TIMER_IRQ
    assert kernel.uc.reg_read(A.UC_ARM_REG_R0 + 10) == 5
    # LR in IRQ mode is 4 past the instruction the IRQ came before: `b .`.
    assert kernel.uc.reg_read(A.UC_ARM_REG_LR) == VIRTUAL + MAPPED_AT + 4 * len(MAPPED)
    assert f"KERNEL| the decompressed kernel starts at {ENTRY:#x}" in out
    assert f"KERNEL| the kernel maps {ENTRY:#x} at {VIRTUAL:#x}, 0xf8000 bytes" in out
    assert "KERNEL| 4 timer accesses and 1 unmasks hooked" in out


def test_a_tree_with_no_timer_is_refused():
    cpu32 = make_cpu32()
    cpu32.mem_write(TREE, make_tree(timer={"compatible": b"other\0"}))
    with pytest.raises(ValueError, match="names no arm,armv8-timer"):
        model(cpu32)


def test_an_abort_at_a_vector_ends_the_run(kernel, capsys):
    uc, vectors, begin = kernel.uc, 0x50000000, ENTRY + 0x200
    uc.mem_write(begin, struct.pack("<I", 0xEF000000))  # svc #0
    uc.reg_write(CP15, (*SCTLR, uc.reg_read(CP15, SCTLR) | SCTLR_M))
    uc.reg_write(CP15, (*VBAR, vectors))
    kernel.run(begin, seconds=5)
    assert kernel.halted
    assert not kernel.reset
    assert f"exception 3 at the vector {vectors + 8:#x}" in capsys.readouterr().out


def test_an_smc_goes_to_the_machine_with_every_modes_banked_registers(kernel, calls):
    uc = kernel.uc
    for value, mode in enumerate((USR, FIQ, IRQ, SVC, ABT, UND)):
        uc.reg_write(A.UC_ARM_REG_CPSR, mode | cpu.CPSR_I)
        uc.reg_write(A.UC_ARM_REG_SP, value)
    uc.reg_write(A.UC_ARM_REG_CPSR, SVC_MASKED)
    uc.reg_write(A.UC_ARM_REG_PC, ENTRY)
    assert kernel.deliver(cpu.EXCP_SMC)
    ((pc, cpsr, regs),) = calls
    assert (pc, cpsr) == (ENTRY, SVC_MASKED)
    assert len(regs) == 31
    # SP_usr is x13, SP_irq x17, SP_svc x19, SP_abt x21, SP_und x23 and SP_fiq x29.
    assert [regs[n] for n in (13, 17, 19, 21, 23, 29)] == [0, 2, 3, 4, 5, 1]
    assert [uc.reg_read(A.UC_ARM_REG_R0 + n) for n in range(4)] == [1, 2, 3, 4]
    assert uc.reg_read(A.UC_ARM_REG_CPSR) == SVC_MASKED


def test_an_smc_that_does_not_return_is_not_delivered(kernel, capsys):
    kernel.smc = lambda pc, cpsr, regs: None
    assert not kernel.deliver(cpu.EXCP_SMC)
    assert "did not return" in capsys.readouterr().out


def test_mapped_sections_gives_the_offset_and_the_run_of_sections(kernel):
    entries = struct.pack("<3I", RAM | 0xC02, RAM + 0x100000 | 0xC02, RAM + 0x300000 | 0xC02)
    kernel.uc.mem_write(TABLES + (HIGH32 >> 20) * 4, entries)
    assert mapped_sections(kernel.uc, ENTRY) == (HIGH32 - RAM, 0x200000)
