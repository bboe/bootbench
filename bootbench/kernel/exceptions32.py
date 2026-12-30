"""Exceptions into a 32-bit kernel, entered by hand as the core enters them.

Unicorn takes no exception itself: it reports each one to a hook. So each is
entered here into the mode and the vector the exception takes, with LR and SPSR
banked. An abort's status and address come from what QEMU computed for it, which
Unicorn's saved context carries; `fault_offset` finds where.
"""

import struct
from typing import NamedTuple

import unicorn
import unicorn.arm_const as A

from ..cp15 import (
    CP15,
    DACR,
    DFAR,
    DFSR,
    IFAR,
    IFSR,
    SCTLR,
    SCTLR_EE,
    SCTLR_M,
    SCTLR_TE,
    SCTLR_V,
    TTBR0,
    VBAR,
)
from ..cpu import (
    CPSR_I,
    EXCP_BKPT,
    EXCP_DATA_ABORT,
    EXCP_PREFETCH_ABORT,
    EXCP_SWI,
    EXCP_UDEF,
    THUMB,
)

# CPSR: the mode bits, and each mode by its value in them.
MODE = 0x1F
USR, FIQ, IRQ, SVC, ABT, UND = 0x10, 0x11, 0x12, 0x13, 0x17, 0x1B
# The asynchronous abort mask, the endianness bit, and the IT and J bits an
# exception entry clears.
CPSR_A, CPSR_E = 0x100, 0x200
IT_J = 0x0600FC00 | 0x01000000
HIGH_VECTORS, VECTORS_SIZE = 0xFFFF0000, 0x20
# The status of an abort: a debug event, and no section descriptor for the address.
DEBUG_EVENT, TRANSLATION_SECTION = 0x2, 0x5


class Entry(NamedTuple):
    """How the core enters an exception.

    LR holds the address Unicorn reports plus `arm` or `thumb`. Unicorn reports
    the address past an SVC, and the instruction itself for the others.
    """

    mode: int
    vector: int
    arm: int
    thumb: int
    # Whether it masks asynchronous aborts.
    abort: bool


# A BKPT is a prefetch abort with a debug event's status.
ENTRIES = {
    EXCP_UDEF: Entry(UND, 0x04, 4, 2, abort=False),
    EXCP_SWI: Entry(SVC, 0x08, 0, 0, abort=False),
    EXCP_PREFETCH_ABORT: Entry(ABT, 0x0C, 4, 4, abort=True),
    EXCP_BKPT: Entry(ABT, 0x0C, 4, 4, abort=True),
    EXCP_DATA_ABORT: Entry(ABT, 0x10, 8, 8, abort=True),
}
IRQ_ENTRY = Entry(IRQ, 0x18, 4, 4, abort=True)


class Exceptions32:
    """What takes `uc` into the kernel's vectors."""

    def __init__(self, uc: unicorn.Uc) -> None:
        self.uc = uc
        self.fault_at = fault_offset()

    def deliver(self, intno: int) -> bool:
        """Enter the exception Unicorn reported; False for one not modeled."""
        uc = self.uc
        if (entry := ENTRIES.get(intno)) is None:
            return False
        if intno in (EXCP_DATA_ABORT, EXCP_PREFETCH_ABORT):
            if self.fault_at is None:
                return False
            context = bytes(uc.context_save())
            fsr, far = struct.unpack_from("<IQ", context, self.fault_at - 4)
            status, address = (DFSR, DFAR) if intno == EXCP_DATA_ABORT else (IFSR, IFAR)
            uc.reg_write(CP15, (*status, fsr))
            uc.reg_write(CP15, (*address, far & 0xFFFFFFFF))
        elif intno == EXCP_BKPT:
            uc.reg_write(CP15, (*IFSR, DEBUG_EVENT))
            uc.reg_write(CP15, (*IFAR, self.pc()))
        self.enter(entry)
        return True

    def enter(self, entry: Entry) -> None:
        """Enter the kernel's vector for `entry`, from where the CPU is, as the core does."""
        uc = self.uc
        pc, cpsr = self.pc(), uc.reg_read(A.UC_ARM_REG_CPSR)
        sctlr = uc.reg_read(CP15, SCTLR)
        new = cpsr & ~(MODE | THUMB | IT_J | CPSR_E) | entry.mode | CPSR_I
        new |= CPSR_A if entry.abort else 0
        new |= (THUMB if sctlr & SCTLR_TE else 0) | (CPSR_E if sctlr & SCTLR_EE else 0)
        # The CPSR write switches to the mode's banked SPSR and LR.
        uc.reg_write(A.UC_ARM_REG_CPSR, new)
        uc.reg_write(A.UC_ARM_REG_SPSR, cpsr)
        uc.reg_write(A.UC_ARM_REG_LR, pc + (entry.thumb if cpsr & THUMB else entry.arm))
        # Bit 0 of the PC selects Thumb.
        uc.reg_write(A.UC_ARM_REG_PC, self.vectors() + entry.vector | (1 if new & THUMB else 0))

    def masked(self) -> bool:
        """Whether the CPU has IRQs masked."""
        return bool(self.uc.reg_read(A.UC_ARM_REG_CPSR) & CPSR_I)

    def pc(self) -> int:
        pc: int = self.uc.reg_read(A.UC_ARM_REG_PC)
        return pc

    def take_irq(self) -> None:
        """Enter IRQ mode at the kernel's IRQ vector, as the core does."""
        self.enter(IRQ_ENTRY)

    def vectors(self) -> int:
        """Where the exception vectors are: high, or at VBAR."""
        if self.uc.reg_read(CP15, SCTLR) & SCTLR_V:
            return HIGH_VECTORS
        base: int = self.uc.reg_read(CP15, VBAR)
        return base


def fault_offset() -> int | None:
    """Where Unicorn's saved context keeps the address of the last abort, or None.

    QEMU computes an abort's status and address as the core does, and keeps them
    in its CPU state, the status in the word before the address. Unicorn's hook
    is not given them, but its saved context is that state. A load from an address
    nothing maps, on a CPU of its own, finds the place.
    """
    uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
    uc.ctl_set_cpu_model(A.UC_CPU_ARM_CORTEX_A7)
    uc.mem_map(0, 0x10000)
    # A first-level table at 0x4000 that maps only the first MB, to itself; then
    # `ldr r0, [r1]; b .` at 0x1000.
    uc.mem_write(0x4000, struct.pack("<I", 0xC02))
    uc.mem_write(0x1000, struct.pack("<2I", 0xE5910000, 0xEAFFFFFE))
    uc.reg_write(CP15, (*TTBR0, 0x4000))
    uc.reg_write(CP15, (*DACR, 0xFFFFFFFF))
    uc.reg_write(CP15, (*SCTLR, uc.reg_read(CP15, SCTLR) | SCTLR_M))
    probe = 0x5A5A5124
    uc.reg_write(A.UC_ARM_REG_R1, probe)
    uc.hook_add(unicorn.UC_HOOK_INTR, lambda uc, intno, data: uc.emu_stop())
    uc.emu_start(0x1000, 0x1004, count=1)
    uc.reg_write(A.UC_ARM_REG_R1, 0)
    context = bytes(uc.context_save())
    at = context.find(struct.pack("<Q", probe))
    if at < 4 or struct.unpack_from("<I", context, at - 4)[0] != TRANSLATION_SECTION:
        print("KERNEL| no abort status in Unicorn's context: aborts are not delivered")
        return None
    return at
