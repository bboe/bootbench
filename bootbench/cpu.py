"""What Unicorn's CPUs lack, and how each gap is filled.

Unicorn raises "invalid" on a few instructions the parts implement. Each gap here
is filled as narrowly as firmware needs: what the hardware would do with it is
not modeled beyond that.
"""

import struct

import unicorn
import unicorn.arm_const as A

# CPSR's Thumb bit.
THUMB = 0x20
# `mrc` or `mcr p15, 0, rt, c12, c0, 2`, RMR, with the direction bit and rt masked
# off. The code writes the reset address to a register of the SoC's, sets
# RMR's AA64 bit and then RR, and the core resets at its next `wfi`: a warm reset
# into AArch64 at that address.
RMR, RMR_MASK, MRC = 0xEE0C0F50, 0xFFEF0FFF, 1 << 20
AA64, RR = 1, 2
WFI_ARM, WFI_THUMB = 0xE320F003, 0xBF30
# How far past the write that sets RR the `wfi` is looked for.
WFI_REACH = 0x40


class WarmReset:
    """RMR, which Unicorn's 32-bit CPU does not implement, and the reset it requests.

    A read returns what was last written; a write is kept. Once RR is set, the
    next `wfi` is the reset: the run stops there, with the registers as the core
    keeps them across it.
    """

    def __init__(self) -> None:
        self.rmr = 0
        # r0-r12 at the reset, once there was one.
        self.regs: list[int] | None = None

    def on_code(self, uc: unicorn.Uc, addr: int, size: int, data: object) -> None:
        word = int.from_bytes(uc.mem_read(addr, size), "little")
        if word in (WFI_ARM, WFI_THUMB) and self.regs is None:
            self.regs = arm_regs(uc)
            print(
                f"warm reset at the wfi at {addr:#x}"
                + ("" if self.rmr & AA64 else ", into AArch32")
            )
            uc.emu_stop()

    def on_invalid(self, uc: unicorn.Uc, data: object) -> bool:
        """Carry out an RMR access; False for any other instruction."""
        pc, word = instruction(uc)
        if word & RMR_MASK != RMR:
            return False
        rt = register(word >> 12 & 0xF)
        if word & MRC:
            uc.reg_write(rt, self.rmr)
        else:
            self.rmr = uc.reg_read(rt)
            if self.rmr & RR:
                uc.hook_add(unicorn.UC_HOOK_CODE, self.on_code, begin=pc, end=pc + WFI_REACH)
                # A hook is not called in code that was translated before it.
                uc.ctl_remove_cache(pc, pc + WFI_REACH + 4)
        step_over(uc)
        return True


def arm_regs(uc: unicorn.Uc, count: int = 13) -> list[int]:
    """r0 up, `count` of them, from a 32-bit CPU."""
    return [uc.reg_read(A.UC_ARM_REG_R0 + n) for n in range(count)]


def instruction(uc: unicorn.Uc) -> tuple[int, int]:
    """The address of a 32-bit CPU's instruction, and its four bytes as one word.

    A coprocessor instruction is the same word in ARM and in Thumb, but Thumb stores its high
    half first.
    """
    pc = uc.reg_read(A.UC_ARM_REG_PC)
    low, high = struct.unpack("<2H", uc.mem_read(pc, 4))
    if uc.reg_read(A.UC_ARM_REG_CPSR) & THUMB:
        low, high = high, low
    return pc, high << 16 | low


def register(n: int) -> int:
    """Unicorn's number for `rN`, as an instruction names it. Those of sp and lr are not in line."""
    numbers: dict[int, int] = {13: A.UC_ARM_REG_SP, 14: A.UC_ARM_REG_LR}
    return numbers.get(n, A.UC_ARM_REG_R0 + n)


def step_over(uc: unicorn.Uc) -> None:
    """Go on past a four-byte instruction. A write of the PC picks Thumb by its bit 0."""
    thumb = 1 if uc.reg_read(A.UC_ARM_REG_CPSR) & THUMB else 0
    uc.reg_write(A.UC_ARM_REG_PC, uc.reg_read(A.UC_ARM_REG_PC) + 4 | thumb)
