"""What a core keeps at EL3, for a CPU that runs BL31 at EL1.

Unicorn runs AArch64 at EL1 and offers no way to ask for EL3. BL31 runs there all
the same, and each instruction that would tell it so is stood in for: the MRS and
MSR of a register only EL3 has trap and are answered from `El3`, and the few that
Unicorn takes and gets wrong are found in the image by their encoding and stepped
over.
"""

import collections
import struct
from collections.abc import Callable
from typing import Any

import unicorn
import unicorn.arm64_const as A

from .sysregs import EL1H_MASKED, LOWER_AARCH32, SCTLR_EL1, SYSREG

# A hook on one instruction: the CPU, its address and size, and Unicorn's own data.
type CodeHook = Callable[[unicorn.Uc, int, int, Any], object]

# MRS and MSR with a register operand. Bits 31 to 22 name the pair, bit 21 says
# which way round, and the five fields that name the system register follow: op0
# at bit 19, op1 at 16, CRn at 12, CRm at 8 and op2 at 5, with the general
# register in the low five bits. `mrs x1, sctlr_el3` is 0xD53E1001, which decodes
# as a read of (3, 6, 1, 0, 0).
MRS_MSR = 0b1101010100
# System registers by their five fields, as an MRS or MSR names them: SCR_EL3 is
# (3, 6, 1, 1, 0).
SCR_EL3, SPSR_EL3, ELR_EL3, ESR_EL3 = 0xF088, 0xF200, 0xF201, 0xF290
SP_EL1, VBAR_EL3 = 0xE208, 0xF600
# SCR_EL3's NS bit, with which the lower ELs run in the normal world, and its RW bit,
# which makes the next one AArch64.
SCR_NS, SCR_RW = 1, 1 << 10
# SCR_EL3 and HCR_EL2 as Unicorn's raw register access names them: see `sysregs`.
# HCR_EL2's RW bit makes EL1 AArch64.
CP_SCR_EL3, HCR_EL2, HCR_RW = (1, 1, 3, 6, 0), (1, 1, 3, 4, 0), 1 << 31
# An SMC taken to EL3: ESR's class for one from AArch64 and one from AArch32, each
# with the 32-bit instruction bit, and the vector for a synchronous exception from
# a lower EL that runs AArch64.
ESR_SMC64, ESR_SMC32 = 0x17 << 26 | 1 << 25, 0x13 << 26 | 1 << 25
LOWER_AARCH64 = 0x400
# SPSR: bit 4 marks AArch32, bits 3:2 give the EL, and bit 0 selects SP_ELx over
# SP_EL0.
SPSR_A32, SPSR_EL, SPSEL = 0x10, 0xC, 0x1

# The general register an instruction names in its low five bits, which every
# encoding below leaves clear.
XT = 0x1F
# `eret` is the hand-off out of EL3, and neither half of it works here. Unicorn
# accepts `msr elr_el3` without trapping and **drops it**: the register reads back
# 0 afterwards. Its `eret` then returns through `ELR_EL1`, which nothing wrote. So
# the emulator keeps its own `ELR_EL3`, taking the value at the write and using it
# at the return. Both instructions are found by their encoding, not by address, so
# this does not depend on one build's layout: `msr elr_el3, xN` is 0xD51E4020 plus
# N, and TF-A's `el3_exit` has the only one.
ERET, MSR_ELR_EL3 = 0xD69F03E0, 0xD51E4020
# CurrentEL, which reads EL1 here and EL3 on the part. TF-A can assert
# `IS_IN_EL(3)` in `enable_mmu_el3`, so `mrs xN, CurrentEL`, 0xD5384240 plus N,
# answers 3 in bits 3:2.
MRS_CURRENTEL, CURRENTEL_EL3 = 0xD5384240, 3 << 2
# MIDR_EL1, for a BL31 whose CPU table holds no part Unicorn offers. TF-A asserts
# in `reset_handler` when no entry matches, and Unicorn has no A35 and will not
# take a write to MIDR. So each `mrs xN, midr_el1`, 0xD5380000 plus N, is
# answered with the part's own value and stepped over.
MRS_MIDR = 0xD5380000
# `mrs xN, sctlr_el1` and `msr sctlr_el1, xN`, plus N.
MRS_SCTLR_EL1, MSR_SCTLR_EL1 = 0xD5381000, 0xD5181000

# x0 up. Unicorn numbers x0 to x28 in a run but x29 and x30 elsewhere.
XREGS = (
    *(A.UC_ARM64_REG_X0 + n for n in range(29)),
    A.UC_ARM64_REG_X29,
    A.UC_ARM64_REG_X30,
)


class El3:
    """EL3's registers, and the moves in and out of it, for the BL31 `uc` runs.

    **What the registers do is not modeled.** A read returns what was last written,
    or 0, so BL31 enables no MMU and no caches here, and its vectors are used only
    for an SMC. The read-back is what `TPIDR_EL3` needs: a BL31 can keep its per-CPU
    data pointer there, and a 0 sends it to a low address.
    """

    @property
    def non_secure(self) -> bool:
        """Whether the ELs below run in the normal world."""
        return bool(self.registers.get(SCR_EL3, 0) & SCR_NS)

    @property
    def spsr(self) -> int:
        return self.registers.get(SPSR_EL3, EL1H_MASKED)

    def __init__(self, uc: unicorn.Uc, midr: int | None = None) -> None:
        self.uc, self.midr = uc, midr
        # What BL31 last wrote to each trapped register, keyed by its five fields.
        self.registers: dict[int, int] = {}
        # Where BL31's next `eret` goes, which is not read back out of `registers`.
        self.elr = 0
        # SP_EL3, which is SP_EL1 here, as BL31 last left it at an `eret`.
        self.sp = 0
        # EL1 and EL3 are one translation regime here, so the CPU's SCTLR_EL1 is off
        # while BL31 runs, and BL31 reads and writes this value, kept for EL1.
        self.sctlr_el1: int = uc.reg_read(SYSREG, SCTLR_EL1)
        # How often each trapped access ran, by its address.
        self.skipped: collections.Counter[str] = collections.Counter()
        # In the Non-secure state Unicorn takes EL1's width from HCR_EL2.RW, which a
        # kernel sets in its own EL2 setup. Nothing here runs at EL2, so the bit is
        # set from the start, as if the part had no EL2.
        uc.reg_write(SYSREG, (*HCR_EL2, HCR_RW))

    def access(self, pc: int) -> bool:
        """Answer the trapped MRS or MSR at `pc` and step over it; False for anything else.

        `ELR_EL3` never gets here: a write of it does not trap. `SCR_EL3` is kept
        and also written to the CPU: its RW bit is what makes EL1 AArch64. Left
        clear, Unicorn walks EL1's page tables in the AArch32 format, and the TEE's
        first fetch with its MMU on aborts.
        """
        word = self.word(pc)
        if word >> 22 != MRS_MSR:
            return False
        name = word >> 5 & 0xFFFF
        if word >> 21 & 1:
            self.set_operand(word, self.registers.get(name, 0))
        else:
            self.registers[name] = value = self.operand(word)
            if name == SCR_EL3:
                self.uc.reg_write(SYSREG, (*CP_SCR_EL3, value))
        self.skipped[f"{pc:#x}"] += 1
        self.uc.reg_write(A.UC_ARM64_REG_PC, pc + 4)
        return True

    def constant(self, value: int) -> CodeHook:
        """A stand-in for an MRS that always reads `value`."""
        return lambda uc, addr, size, data: self.read_as(addr, value)

    def enter_el1(self) -> None:
        """Return to EL1 where `elr` and SPSR_EL3 say, on the state BL31 keeps for it."""
        uc, spsr = self.uc, self.spsr
        # Nothing here runs at EL2, and Unicorn does not move to EL2 on a write to
        # PSTATE: it keeps EL1 while PSTATE reads EL2, and a kernel that sets up EL1
        # then runs with no MMU. So a return to EL2 goes to EL1 in the same SP mode,
        # as on a part with no EL2. Linux boots either way.
        if spsr & SPSR_EL == 2 << 2:
            spsr = spsr & ~SPSR_EL | 1 << 2
            print(f"EL2 is not modeled: entering at EL1, SPSR {spsr:#x}")
        sp_el1 = self.registers.get(SP_EL1, 0)
        if spsr & SPSEL:
            uc.reg_write(A.UC_ARM64_REG_SP, sp_el1)
        else:
            uc.reg_write(A.UC_ARM64_REG_SP_EL1, sp_el1)
            uc.reg_write(A.UC_ARM64_REG_SP, uc.reg_read(A.UC_ARM64_REG_SP_EL0))
        uc.reg_write(SYSREG, (*SCTLR_EL1, self.sctlr_el1))
        uc.reg_write(A.UC_ARM64_REG_PSTATE, spsr)
        uc.reg_write(A.UC_ARM64_REG_PC, self.elr)

    def enter_vector(self, pc: int, spsr: int) -> None:
        """Take an SMC, which returns to `pc`, from the EL `spsr` describes."""
        uc = self.uc
        esr, offset = (ESR_SMC32, LOWER_AARCH32) if spsr & SPSR_A32 else (ESR_SMC64, LOWER_AARCH64)
        self.registers[ELR_EL3] = self.elr = pc
        self.registers[SPSR_EL3] = spsr
        self.registers[ESR_EL3] = esr
        self.sctlr_el1 = uc.reg_read(SYSREG, SCTLR_EL1)
        # BL31 runs on physical addresses: its own MMU is not modeled.
        uc.reg_write(SYSREG, (*SCTLR_EL1, self.sctlr_el1 & ~1))
        uc.reg_write(A.UC_ARM64_REG_PSTATE, EL1H_MASKED)
        uc.reg_write(A.UC_ARM64_REG_SP, self.sp)
        uc.reg_write(A.UC_ARM64_REG_PC, self.registers.get(VBAR_EL3, 0) + offset)

    def install(self, load: int, image: bytes, on_eret: Callable[[int], object]) -> None:
        """Hook each instruction of `image`, loaded at `load`, that needs a stand-in."""
        stand_ins: dict[int, CodeHook] = {
            ERET: lambda uc, addr, size, data: on_eret(addr),
            MRS_CURRENTEL: self.constant(CURRENTEL_EL3),
            MRS_SCTLR_EL1: self.on_read_sctlr_el1,
            MSR_ELR_EL3: self.on_write_elr,
            MSR_SCTLR_EL1: self.on_write_sctlr_el1,
        }
        if self.midr is not None:
            stand_ins[MRS_MIDR] = self.constant(self.midr)
        for index, (word,) in enumerate(struct.iter_unpack("<I", image[: len(image) & ~3])):
            if (hook := stand_ins.get(word & ~XT)) is not None:
                at = load + 4 * index
                self.uc.hook_add(unicorn.UC_HOOK_CODE, hook, begin=at, end=at)

    def on_read_sctlr_el1(self, uc: unicorn.Uc, addr: int, size: int, data: Any) -> None:
        self.read_as(addr, self.sctlr_el1)

    def on_write_elr(self, uc: unicorn.Uc, addr: int, size: int, data: Any) -> None:
        self.elr = self.operand(self.word(addr))

    def on_write_sctlr_el1(self, uc: unicorn.Uc, addr: int, size: int, data: Any) -> None:
        self.sctlr_el1 = self.operand(self.word(addr))
        uc.reg_write(A.UC_ARM64_REG_PC, addr + 4)

    def operand(self, word: int) -> int:
        """The value of the general register `word` names; xzr is 0."""
        n = word & XT
        return self.uc.reg_read(XREGS[n]) if n < len(XREGS) else 0

    def read_as(self, addr: int, value: int) -> None:
        """Answer the MRS at `addr` with `value`, and step over it."""
        self.set_operand(self.word(addr), value)
        self.uc.reg_write(A.UC_ARM64_REG_PC, addr + 4)

    def reset(self) -> None:
        """What a reset of the core does to EL3.

        It clears the registers BL31 keeps here, SCTLR_EL3's MMU bit among them,
        which TF-A asserts is off before it turns its MMU on. Its warm entry sets
        each again, and restores the EL1 state it saved.
        """
        self.registers.clear()
        self.uc.reg_write(A.UC_ARM64_REG_PSTATE, EL1H_MASKED)

    def set_operand(self, word: int, value: int) -> None:
        """Write the general register `word` names; a write to xzr is dropped."""
        if (n := word & XT) < len(XREGS):
            self.uc.reg_write(XREGS[n], value)

    def take_smc(self, pc: int) -> None:
        """Take an SMC that this CPU made at EL1, which returns to `pc`.

        Unicorn reports the SMC and takes no exception. What the core would save
        goes where BL31's trapped reads find it, and BL31 gets back the stack it
        left at its last `eret`. The SMC's immediate is not decoded: SMCCC passes
        its arguments in registers.
        """
        uc = self.uc
        spsr = uc.reg_read(A.UC_ARM64_REG_PSTATE)
        sp = uc.reg_read(A.UC_ARM64_REG_SP)
        if spsr & SPSEL:
            self.registers[SP_EL1] = sp
        else:
            self.registers[SP_EL1] = uc.reg_read(A.UC_ARM64_REG_SP_EL1)
            uc.reg_write(A.UC_ARM64_REG_SP_EL0, sp)
        self.enter_vector(pc, spsr)

    def word(self, addr: int) -> int:
        return int.from_bytes(self.uc.mem_read(addr, 4), "little")
