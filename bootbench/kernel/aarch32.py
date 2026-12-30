"""Exceptions from 32-bit user space under a 64-bit kernel.

Unicorn runs AArch32 at EL0, but in that state its AArch64 registers are stale,
and a write to PSTATE does not leave AArch32. So an exception from there is
entered through QEMU's CPU state, which Unicorn's saved context holds.
"""

import ctypes
import functools
import struct

import unicorn
import unicorn.arm64_const as A

from .. import cpu
from ..sysregs import EL1H_MASKED, LOWER_AARCH32, SCTLR_EL1, SPSR_EL1, SYSREG, VBAR_EL1

# Where Unicorn 2.1.4's saved context keeps QEMU's CPUARMState fields: r0-r15,
# x0-x30, PSTATE and the AArch64 flag; the flags and the condition state a CPSR
# is made of; DAIF and SP_EL1; and the syndrome and address of the last exception.
# `Aarch32.works` checks them on a CPU of its own.
CTX_REGS, CTX_XREGS, CTX_PSTATE, CTX_AARCH64 = 0x28, 0x68, 0x170, 0x174
CTX_CF, CTX_VF, CTX_NF, CTX_ZF, CTX_QF, CTX_GE, CTX_THUMB, CTX_CONDEXEC = range(0x230, 0x250, 4)
CTX_DAIF, CTX_SP_EL1, CTX_SYNDROME, CTX_VADDRESS = 0x258, 0x288, 0xBF8, 0xC00
# A CPSR's user mode, and the A, I and F masks, which DAIF holds at the same bits.
USR_MODE, AIF = 0x10, 0x1C0


class State32:
    """What an exception from AArch32 needs of QEMU's CPU state, read from a saved context."""

    def __init__(self, raw: bytes) -> None:
        self.raw = raw
        self.regs = struct.unpack_from("<16I", raw, CTX_REGS)
        self.daif: int = struct.unpack_from("<Q", raw, CTX_DAIF)[0]
        self.sp_el1: int = struct.unpack_from("<Q", raw, CTX_SP_EL1)[0]
        self.syndrome = self._word(CTX_SYNDROME)
        self.vaddress: int = struct.unpack_from("<Q", raw, CTX_VADDRESS)[0]
        # The CPSR as QEMU's cpsr_read makes it, in user mode.
        condition = self._word(CTX_CONDEXEC)
        self.cpsr = (
            self._word(CTX_NF) & 0x80000000
            | (self._word(CTX_ZF) == 0) << 30
            | (self._word(CTX_CF) & 1) << 29
            | (self._word(CTX_VF) >> 31) << 28
            | (self._word(CTX_QF) != 0) << 27
            | (condition & 3) << 25
            | (condition >> 2) << 10
            | (self._word(CTX_GE) & 0xF) << 16
            | (self._word(CTX_THUMB) & 1) << 5
            | self.daif & AIF
            | USR_MODE
        )

    def _word(self, at: int) -> int:
        word: int = struct.unpack_from("<I", self.raw, at)[0]
        return word


class Aarch32:
    """The AArch32 state of a 64-bit CPU at EL0, and the way out of it.

    To enter EL1, r0-r14 go to x0-x14, as the core maps them, the context's
    AArch64 flag is set, and the context is restored. ELR, SPSR, ESR, FAR, SP and
    PC are then written as for an exception from AArch64. The kernel's `eret` back
    to AArch32 is the CPU's own.
    """

    @staticmethod
    @functools.cache
    def works() -> bool:
        """Whether the context holds the fields where `CTX_` says.

        EL1 returns to AArch32 EL0, which runs `mov r0, #0x5a` and `svc #7`.
        The SVC must be reported with its syndrome, r0 and the PC past it, and
        entering its vector must give x0 and ELR back in AArch64.
        """
        uc = unicorn.Uc(unicorn.UC_ARCH_ARM64, unicorn.UC_MODE_ARM)
        uc.ctl_set_cpu_model(A.UC_CPU_ARM64_MAX)
        uc.mem_map(0, 0x10000)
        uc.mem_write(0x1000, struct.pack("<I", 0xD69F03E0))  # eret
        uc.mem_write(0x2000, struct.pack("<2I", 0xE3A0005A, 0xEF000007))
        uc.reg_write(SYSREG, (*VBAR_EL1, 0x8000))
        uc.reg_write(A.UC_ARM64_REG_PSTATE, EL1H_MASKED)
        uc.reg_write(A.UC_ARM64_REG_ELR_EL1, 0x2000)
        uc.reg_write(SYSREG, (*SPSR_EL1, USR_MODE))
        seen: list[int] = []

        def on_exception(uc: unicorn.Uc, intno: int, data: object) -> None:
            seen.append(intno)
            uc.emu_stop()

        uc.hook_add(unicorn.UC_HOOK_INTR, on_exception)
        try:
            uc.emu_start(0x1000, 0xFFFF, count=4)
        except unicorn.UcError:
            return False
        view = Aarch32(uc)
        state = view.state()
        if seen != [cpu.EXCP_SWI] or state is None:
            return False
        if (state.regs[0], state.regs[15], state.syndrome) != (0x5A, 0x2008, 0x46000007):
            return False
        view.enter(state, LOWER_AARCH32, state.syndrome, None)
        return (
            view.state() is None
            and uc.reg_read(A.UC_ARM64_REG_X0) == 0x5A
            and uc.reg_read(A.UC_ARM64_REG_ELR_EL1) == 0x2008
            and uc.reg_read(A.UC_ARM64_REG_PC) == 0x8000 + LOWER_AARCH32
        )

    def __init__(self, uc: unicorn.Uc) -> None:
        self.uc = uc

    def enter(self, state: State32, offset: int, esr: int | None, far: int | None) -> None:
        """Enter the kernel's vector `offset` from `state`."""
        uc = self.uc
        raw = bytearray(state.raw)
        for n, value in enumerate(state.regs[:15]):
            struct.pack_into("<Q", raw, CTX_XREGS + 8 * n, value)
        struct.pack_into("<II", raw, CTX_PSTATE, EL1H_MASKED, 1)
        context = uc.context_save()
        ctypes.memmove(context.context, bytes(raw), len(raw))
        uc.context_restore(context)
        uc.reg_write(A.UC_ARM64_REG_PSTATE, EL1H_MASKED)
        uc.reg_write(A.UC_ARM64_REG_SP, state.sp_el1)
        uc.reg_write(A.UC_ARM64_REG_ELR_EL1, state.regs[15])
        uc.reg_write(SYSREG, (*SPSR_EL1, state.cpsr))
        if esr is not None:
            uc.reg_write(A.UC_ARM64_REG_ESR_EL1, esr)
        if far is not None:
            uc.reg_write(A.UC_ARM64_REG_FAR_EL1, far)
        # The EL Unicorn translates for is recomputed by a write to SCTLR_EL1.
        uc.reg_write(SYSREG, (*SCTLR_EL1, uc.reg_read(SYSREG, SCTLR_EL1)))
        uc.reg_write(A.UC_ARM64_REG_PC, uc.reg_read(SYSREG, VBAR_EL1) + offset)

    def state(self) -> State32 | None:
        """The CPU's AArch32 state, or None while it runs AArch64."""
        raw = bytes(self.uc.context_save())
        if struct.unpack_from("<I", raw, CTX_AARCH64)[0]:
            return None
        return State32(raw)
