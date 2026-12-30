"""What Unicorn's CPUs lack, and how each gap is filled.

Unicorn reports an exception to a hook and takes none itself, and it raises
"invalid" on a few instructions the parts implement. Each gap here is filled as
narrowly as firmware needs: what the hardware would do with it is not modeled
beyond that.
"""

import collections
import struct

import unicorn
import unicorn.arm_const as A

# QEMU's exception numbers, as a `UC_HOOK_INTR` hook is given them.
EXCP_UDEF, EXCP_SWI, EXCP_PREFETCH_ABORT, EXCP_DATA_ABORT, EXCP_BKPT, EXCP_SMC = 1, 2, 3, 4, 7, 13
# CPSR: Thumb, and the IRQ mask.
THUMB, CPSR_I = 0x20, 0x80
# The CP15 `(CRn, CRm)` pairs the GICv3 CPU interface answers on, which Unicorn's
# 32-bit ARM cores do not implement: the `ICC_*` block, and the priority mask.
GICV3_CP15 = frozenset(((12, 8), (12, 9), (12, 11), (12, 12), (4, 6)))
# `mrrc` and `mcrr`, as bits 27-20 name them.
MRRC, MCRR = 0xC5, 0xC4
# What `map_page` maps at a time, and what it maps where that does not fit.
PAGE, SMALL_PAGE = 0x10000, 0x1000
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


class WideMoves:
    """The 64-bit coprocessor moves, which Unicorn does not implement.

    A boot ROM can reach a CP15 register that the implementation defines with them,
    as `mrrc p15, #1, r0, r1, c15` does. Without this a run ends there with
    UC_ERR_INSN_INVALID.

    **A read answers 0 and a write is dropped**, which is a guess: what the register
    holds is not known here. Code that only sets or clears a bit of it goes on.
    """

    def __init__(self) -> None:
        self.skipped: collections.Counter[int] = collections.Counter()

    def on_invalid(self, uc: unicorn.Uc, data: object) -> bool:
        pc, word = instruction(uc)
        op = (word >> 20) & 0xFF
        if op not in (MRRC, MCRR):
            return False  # not ours: let the run end and report it
        if op == MRRC:
            rt, rt2 = (word >> 12) & 0xF, (word >> 16) & 0xF
            for r in (rt, rt2):
                uc.reg_write(register(r), 0)
        self.skipped[pc] += 1
        step_over(uc)
        return True

    def report(self) -> None:
        if self.skipped:
            print(
                "coprocessor moves skipped:",
                {hex(p): n for p, n in self.skipped.most_common(8)},
            )


def arm_regs(uc: unicorn.Uc, count: int = 13) -> list[int]:
    """r0 up, `count` of them, from a 32-bit CPU."""
    return [uc.reg_read(A.UC_ARM_REG_R0 + n) for n in range(count)]


def gicv3_cpu_interface(uc: unicorn.Uc) -> None:
    """Answer the GICv3 CPU interface registers Unicorn's 32-bit ARM core lacks.

    An ARMv8 part's 32-bit code reaches that interface through CP15, as
    `mrc p15, #N, rX, c12, c12, #M` and the priority mask at `c4, c6`. No ARM CPU
    Unicorn builds implements those, so the instruction raises "invalid" and the run
    stops. They are registers, not behavior: answering a read with what was last
    written, and absorbing a write, takes the code past its own setup. Nothing here
    delivers an interrupt, which is the interface's other half. Any other instruction
    Unicorn calls invalid still stops the run.
    """
    # By the four numbers that name a CP15 register: opc1, CRn, CRm and opc2.
    kept: dict[tuple[int, int, int, int], int] = {}

    def handle(uc: unicorn.Uc, data: object) -> bool:
        _, word = instruction(uc)
        # mrc/mcr: bits 27-24 are 1110 and bit 4 is 1; bits 11-8 name the coprocessor.
        if word & 0x0F000010 != 0x0E000010 or ((word >> 8) & 0xF) != 0xF:
            return False
        opc1, read, crn = (word >> 21) & 7, (word >> 20) & 1, (word >> 16) & 0xF
        rt, opc2, crm = (word >> 12) & 0xF, (word >> 5) & 7, word & 0xF
        if (crn, crm) not in GICV3_CP15:
            return False
        at = register(rt)
        where = (opc1, crn, crm, opc2)
        if read:
            uc.reg_write(at, kept.get(where, 0))
        else:
            kept[where] = uc.reg_read(at)
        step_over(uc)
        return True

    uc.hook_add(unicorn.UC_HOOK_INSN_INVALID, handle)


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


def map_page(
    uc: unicorn.Uc, access: int, addr: int, size: int, pc: int, whom: str, allowed: bool = True
) -> bool:
    """Map the page an access outside every mapping reached, for `whom`; it reads 0.

    A kernel reaches registers by physical addresses its device tree gives, and
    those are device knowledge, so they are not mapped up front. A fetch, or an
    access that is not `allowed`, ends the run instead.
    """
    print(f"UNMAPPED access {access} at {addr:#x} size {size} pc {pc:#x}")
    if not allowed or access == unicorn.UC_MEM_FETCH_UNMAPPED:
        return False
    page, length = addr & ~(PAGE - 1), PAGE
    if any(begin < page + PAGE and page <= end for begin, end, _ in uc.mem_regions()):
        page, length = addr & ~(SMALL_PAGE - 1), SMALL_PAGE
    uc.mem_map(page, length)
    print(f"mapped {page:#x}-{page + length - 1:#x} for {whom}: it reads 0")
    return True


def register(n: int) -> int:
    """Unicorn's number for `rN`, as an instruction names it. Those of sp and lr are not in line."""
    numbers: dict[int, int] = {13: A.UC_ARM_REG_SP, 14: A.UC_ARM_REG_LR}
    return numbers.get(n, A.UC_ARM_REG_R0 + n)


def step_over(uc: unicorn.Uc) -> None:
    """Go on past a four-byte instruction. A write of the PC picks Thumb by its bit 0."""
    thumb = 1 if uc.reg_read(A.UC_ARM_REG_CPSR) & THUMB else 0
    uc.reg_write(A.UC_ARM_REG_PC, uc.reg_read(A.UC_ARM_REG_PC) + 4 | thumb)
