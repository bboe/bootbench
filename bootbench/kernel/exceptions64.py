"""Exceptions into a 64-bit kernel, entered by hand as the core enters them.

Unicorn takes no exception itself: it reports each one to a hook. It computes the
syndrome but does not write ESR or FAR when a hook takes the exception, so they
are worked out again here: the address from the faulting instruction, the fault
from a walk of the page tables.
"""

import unicorn
import unicorn.arm64_const as A

from .. import cpu
from ..sysregs import (
    EL1H_MASKED,
    EL1T_MASKED,
    LOWER_AARCH32,
    PSTATE_I,
    SCTLR_EL1,
    SPSR_EL1,
    SYSREG,
    VBAR_EL1,
)
from .aarch32 import Aarch32, State32
from .access import accessed
from .mmu import Mmu

# Offsets in the vector table: a synchronous exception, or an IRQ 0x80 past it,
# from EL1 on SP_EL0, from EL1 on SP_EL1, and from EL0.
SYNC_EL1T, SYNC_EL1H, SYNC_EL0 = 0x0, 0x200, 0x400
SYNC, IRQ = 0x0, 0x80
# The class each exception has in ESR: an unknown instruction, an SVC, a
# prefetch abort, a data abort and a BRK. The abort classes are the ones from a
# lower EL; from the same EL they are one more.
EC_UNKNOWN, EC_SVC64, EC_IABT_LOWER, EC_DABT_LOWER, EC_BRK64 = 0x0, 0x15, 0x20, 0x24, 0x3C
# ESR: a 32-bit instruction trapped, and a data abort was a write.
IL, WNR = 1 << 25, 1 << 6
ABORTS = (cpu.EXCP_DATA_ABORT, cpu.EXCP_PREFETCH_ABORT)
# What a kernel is entered for, by the exception's number.
SYNCHRONOUS = (cpu.EXCP_UDEF, cpu.EXCP_SWI, cpu.EXCP_BKPT, *ABORTS)


class Exceptions64:
    """What takes `uc` into the kernel's vectors, from AArch64 or from AArch32 EL0."""

    def __init__(self, uc: unicorn.Uc, mmu: Mmu) -> None:
        self.uc, self.mmu = uc, mmu
        self.aarch32 = Aarch32(uc) if Aarch32.works() else None

    def deliver(self, intno: int) -> bool:
        """Enter the synchronous exception Unicorn reported; False for one not modeled."""
        if intno not in SYNCHRONOUS:
            return False
        if self.aarch32 is not None and (state := self.aarch32.state()) is not None:
            far = state.vaddress if intno in ABORTS else None
            self.aarch32.enter(state, LOWER_AARCH32, state.syndrome, far)
            return True
        pstate = self.uc.reg_read(A.UC_ARM64_REG_PSTATE)
        esr, far = self.syndrome(intno, self.uc.reg_read(A.UC_ARM64_REG_PC), pstate >> 2 & 3)
        self.enter(SYNC, pstate, esr, far)
        return True

    def enter(self, kind: int, spsr: int, esr: int | None = None, far: int | None = None) -> None:
        """Enter EL1's vector of `kind`, from where the CPU is, as the core does."""
        uc = self.uc
        pstate, pc = uc.reg_read(A.UC_ARM64_REG_PSTATE), uc.reg_read(A.UC_ARM64_REG_PC)
        el, spsel = pstate >> 2 & 3, pstate & 1
        uc.reg_write(A.UC_ARM64_REG_ELR_EL1, pc)
        uc.reg_write(SYSREG, (*SPSR_EL1, spsr))
        if esr is not None:
            uc.reg_write(A.UC_ARM64_REG_ESR_EL1, esr)
        if far is not None:
            uc.reg_write(A.UC_ARM64_REG_FAR_EL1, far)
        uc.reg_write(A.UC_ARM64_REG_PSTATE, EL1H_MASKED if spsel or el == 0 else EL1T_MASKED)
        if el == 0:
            # SP_EL0 was the live SP, and the write to PSTATE does not swap it for
            # SP_EL1.
            sp_el1 = uc.reg_read(A.UC_ARM64_REG_SP_EL1)
            uc.reg_write(A.UC_ARM64_REG_SP_EL0, uc.reg_read(A.UC_ARM64_REG_SP))
            uc.reg_write(A.UC_ARM64_REG_SP, sp_el1)
            # Nor does it change the EL Unicorn translates for: the next fetch
            # would be EL0's, and kernel text faults. A write to SCTLR_EL1
            # recomputes it, as an exception entry does on the core.
            uc.reg_write(SYSREG, (*SCTLR_EL1, uc.reg_read(SYSREG, SCTLR_EL1)))
        base = SYNC_EL0 if el == 0 else SYNC_EL1H if spsel else SYNC_EL1T
        uc.reg_write(A.UC_ARM64_REG_PC, uc.reg_read(SYSREG, VBAR_EL1) + base + kind)

    def masked(self) -> bool:
        """Whether the CPU has IRQs masked."""
        if (state := self.state32()) is not None:
            return bool(state.daif & PSTATE_I)
        return bool(self.uc.reg_read(A.UC_ARM64_REG_PSTATE) & PSTATE_I)

    def pc(self) -> int:
        if (state := self.state32()) is not None:
            return state.regs[15]
        pc: int = self.uc.reg_read(A.UC_ARM64_REG_PC)
        return pc

    def state32(self) -> State32 | None:
        """The CPU's AArch32 state, or None while it runs AArch64."""
        return None if self.aarch32 is None else self.aarch32.state()

    def syndrome(self, intno: int, pc: int, el: int) -> tuple[int, int | None]:
        """ESR for the exception at `pc` in `el`, and FAR when it is an abort."""
        same = 1 if el else 0
        if intno == cpu.EXCP_DATA_ABORT:
            far, write = accessed(self.uc, self.mmu.word(pc), pc)
            if self.mmu.allows(far, write, el):
                # An access that crosses into the next page faulted there, as
                # a store of a pair 8 bytes before a page's end does. The
                # kernel fixes the page FAR names, so it has to be that one.
                far = (far | 0xFFF) + 1
            wnr = WNR if write else 0
            return EC_DABT_LOWER + same << 26 | IL | wnr | self.mmu.fault(far), far
        if intno == cpu.EXCP_PREFETCH_ABORT:
            return EC_IABT_LOWER + same << 26 | IL | self.mmu.fault(pc), pc
        if intno == cpu.EXCP_UDEF:
            return EC_UNKNOWN << 26 | IL, None
        # The PC is past an SVC, and at a BRK; the immediate is the syndrome.
        svc = intno == cpu.EXCP_SWI
        immediate = self.mmu.word(pc - 4 if svc else pc) >> 5 & 0xFFFF
        return (EC_SVC64 if svc else EC_BRK64) << 26 | IL | immediate, None

    def take_irq(self) -> None:
        """Enter the kernel's IRQ vector, as the core does."""
        if self.aarch32 is not None and (state := self.aarch32.state()) is not None:
            self.aarch32.enter(state, LOWER_AARCH32 + IRQ, None, None)
        else:
            self.enter(IRQ, self.uc.reg_read(A.UC_ARM64_REG_PSTATE))
