"""A 32-bit kernel, from the branch to its zImage on, in a CPU set up as its loader left it.

The zImage decompresses itself in place first. The kernel then turns its MMU on,
and only then do its virtual addresses exist: until that moment its code is
watched by physical address. When the MMU is on, a walk of the kernel's
first-level table gives where it maps itself. The instructions to answer are then
found in the kernel's bytes and hooked at their virtual addresses.

The machine answers the kernel's SMCs.
"""

import enum
import struct
import time
from typing import TYPE_CHECKING

import unicorn
import unicorn.arm_const as A

from .. import cpu as gaps
from .. import emu
from ..cp15 import CNTFRQ, CNTVCT, CP15, SCTLR, SCTLR_M, TTBCR, TTBCR_EAE, TTBR0
from ..printk import Printk
from ..protocols import Attach, Smc, Wire
from . import image as images
from .base import SLICE, Kernel
from .exceptions32 import ABT, FIQ, IRQ, MODE, SVC, UND, USR, VECTORS_SIZE, Exceptions32
from .sites import TimerSite32, sites32

if TYPE_CHECKING:
    from ..emulator import Cpu

# Where EL3 finds each banked register of an AArch32 caller: x13 to x30, in the
# order the architecture's AArch64 view gives them. Hyp's SP is never banked here.
BANKED = (
    (USR, ("SP", "LR")),
    (None, ("SP",)),
    (IRQ, ("LR", "SP")),
    (SVC, ("LR", "SP")),
    (ABT, ("LR", "SP")),
    (UND, ("LR", "SP")),
    (FIQ, ("R8", "R9", "R10", "R11", "R12", "SP", "LR")),
)
# How far from its start the kernel's code is watched for its MMU coming on. The
# image is not this large; the window only has to hold it.
KERNEL_WINDOW = 0x4000000
SECTION = 0x100000
# The size of a first-level table, one word a section.
TABLE_SIZE = 0x4000


class Kernel32(Kernel):
    """The kernel whose zImage is at `entry`, with its device tree at `tree`.

    `smc` answers each SMC.
    """

    exceptions: Exceptions32

    def __init__(
        self,
        cpu: "Cpu",
        tree: int,
        entry: int,
        attach: Attach,
        wire: Wire,
        smc: Smc,
    ) -> None:
        uc = cpu.uc
        super().__init__(
            cpu,
            tree,
            attach,
            Exceptions32(uc),
            count=uc.reg_read(CP15, CNTVCT),
            frequency=uc.reg_read(CP15, CNTFRQ),
        )
        self.entry, self.smc = entry, smc
        # Empty until the kernel is decompressed and mapped.
        self.log = Printk(uc, entry, 0)
        self.timer_sites: dict[int, TimerSite32] = {}
        self.unmasks: frozenset[int] = frozenset()
        # The decompressor leaves the kernel where the zImage was, and jumps there.
        # The zImage's magic is gone then, so the second time `entry` runs is the
        # kernel's.
        self.phase = Phase.ZIMAGE
        # Whether an exception that could not be delivered ended the run for good.
        self.halted = False
        self.progress_hook = uc.hook_add(
            unicorn.UC_HOOK_CODE, self._on_entry, begin=entry, end=entry
        )
        self.wire_devices(wire)
        uc.hook_add(unicorn.UC_HOOK_MEM_UNMAPPED, self._on_unmapped)
        uc.hook_add(unicorn.UC_HOOK_INTR, self._on_exception)
        # An undefined instruction comes here, not to the INTR hook. User space
        # meets one at its first VFP instruction, which the kernel enables on the trap.
        uc.hook_add(unicorn.UC_HOOK_INSN_INVALID, lambda uc, data: self.deliver(gaps.EXCP_UDEF))

    def _call(self) -> bool:
        """Have the machine answer an SMC. The PC is past it, where the kernel goes on."""
        uc = self.uc
        pc, cpsr = self.exceptions.pc(), uc.reg_read(A.UC_ARM_REG_CPSR)
        regs = gaps.arm_regs(uc) + banked(uc, cpsr)
        out = self.smc(pc, cpsr, regs)
        if out is None:
            print(f"KERNEL| the SMC before {pc:#x}, r0 {regs[0]:#x}, did not return")
            return False
        for n, value in enumerate(out):
            uc.reg_write(A.UC_ARM_REG_R0 + n, value)
        return True

    def _on_entry(self, uc: unicorn.Uc, addr: int, size: int, data: object) -> None:
        magic = int.from_bytes(uc.mem_read(self.entry + images.ZIMAGE_MAGIC_AT, 4), "little")
        if self.phase is Phase.ZIMAGE and magic != images.ZIMAGE_MAGIC:
            self.phase = Phase.KERNEL
            self.stop.request()

    def _on_exception(self, uc: unicorn.Uc, intno: int, data: object) -> None:
        pc, vectors = self.exceptions.pc(), self.exceptions.vectors()
        abort = intno in (gaps.EXCP_PREFETCH_ABORT, gaps.EXCP_DATA_ABORT)
        if abort and vectors <= pc < vectors + VECTORS_SIZE:
            # An abort at a vector would only enter that vector again.
            print(f"KERNEL| exception {intno} at the vector {pc:#x}: the vectors are not mapped")
        elif self.deliver(intno):
            return
        elif intno != gaps.EXCP_SMC:
            print(f"KERNEL| exception {intno} at {self.exceptions.pc():#x}, not delivered")
        self.halted = True
        uc.emu_stop()

    def _on_paging(self, uc: unicorn.Uc, addr: int, size: int, data: object) -> None:
        if self.phase is Phase.PAGING and uc.reg_read(CP15, SCTLR) & SCTLR_M:
            self.phase = Phase.MMU
            self.stop.request()

    def _on_timer(self, uc: unicorn.Uc, addr: int, size: int, data: object) -> None:
        """An access to the virtual timer, answered by its model."""
        register, reads, low, high = self.timer_sites[addr]
        if reads:
            value = self.timer.read(register)
            uc.reg_write(low, value & 0xFFFFFFFF)
            if high is not None:
                uc.reg_write(high, value >> 32 & 0xFFFFFFFF)
        else:
            value = uc.reg_read(low)
            if high is not None:
                value |= uc.reg_read(high) << 32
            self.timer.write(register, value)
        uc.reg_write(A.UC_ARM_REG_PC, addr + 4)

    def _on_unmapped(
        self, uc: unicorn.Uc, access: int, addr: int, size: int, value: int, data: object
    ) -> bool:
        """Map a page the kernel reaches outside every mapped window; it reads 0."""
        mapped: bool = gaps.map_page(uc, access, addr, size, self.exceptions.pc(), "the kernel")
        return mapped

    def _watch(self, size: int, offset: int) -> None:
        """Hook the kernel's `size` bytes at `entry`, which it maps at `offset` past them."""
        uc, entry = self.uc, self.entry
        print(f"KERNEL| the kernel maps {entry:#x} at {entry + offset:#x}, {size:#x} bytes")
        self.log = Printk(uc, entry, size)
        image = bytes(uc.mem_read(entry, size))
        self.timer_sites, unmasks = sites32(image, entry + offset)
        self.unmasks = frozenset(unmasks)
        for at in self.timer_sites:
            uc.hook_add(unicorn.UC_HOOK_CODE, self._on_timer, begin=at, end=at)
        print(f"KERNEL| {len(self.timer_sites)} timer accesses and {len(unmasks)} unmasks hooked")

    def deliver(self, intno: int) -> bool:
        return self._call() if intno == gaps.EXCP_SMC else super().deliver(intno)

    def report(self) -> None:
        uc = self.uc
        self.log.poll()
        print(
            f"pc={uc.reg_read(A.UC_ARM_REG_PC):#x} lr={uc.reg_read(A.UC_ARM_REG_LR):#x} "
            f"cpsr={uc.reg_read(A.UC_ARM_REG_CPSR):#x}"
        )
        print(f"KERNEL| {self.irqs} interrupts taken")

    def run(self, begin: int, seconds: float = 0) -> None:
        """Run in slices, so the kernel's timer and devices can interrupt it."""
        deadline = emu.Deadline(seconds)
        while True:
            step = deadline.slice(SLICE)
            started = time.monotonic()
            # An address with bit 0 set starts the run in Thumb, as code in user
            # space can be.
            outcome = self.cpu.run(begin, at_block=True, exits=self.exits, seconds=step)
            if self.reset or self.halted or not outcome.stopped or deadline.over():
                break
            if not self.resume(time.monotonic() - started < step):
                break
            thumb = self.uc.reg_read(A.UC_ARM_REG_CPSR) & gaps.THUMB
            begin = self.exceptions.pc() | (1 if thumb else 0)
        print(outcome)
        self.detach()

    def unmask_exits(self) -> frozenset[int]:
        return self.unmasks

    def update_hooks(self) -> None:
        uc, entry = self.uc, self.entry
        if self.phase is Phase.KERNEL:
            print(f"KERNEL| the decompressed kernel starts at {entry:#x}")
            uc.hook_del(self.progress_hook)
            self.progress_hook = uc.hook_add(
                unicorn.UC_HOOK_CODE, self._on_paging, begin=entry, end=entry + KERNEL_WINDOW - 1
            )
            self.phase = Phase.PAGING
        elif self.phase is Phase.MMU:
            uc.hook_del(self.progress_hook)
            if (found := mapped_sections(uc, entry)) is None:
                print("KERNEL| no section maps the kernel: its timer is not hooked")
            else:
                offset, size = found
                self._watch((entry & ~(SECTION - 1)) + size - entry, offset)
            self.phase = Phase.WATCHED


class Phase(enum.Enum):
    """How far the kernel is, as far as what is hooked goes."""

    # The zImage decompresses itself.
    ZIMAGE = enum.auto()
    # The decompressed kernel is about to start.
    KERNEL = enum.auto()
    # It runs by physical address, and sets its MMU up.
    PAGING = enum.auto()
    # Its MMU is on.
    MMU = enum.auto()
    # Its timer and the places that unmask IRQs are hooked.
    WATCHED = enum.auto()


def banked(uc: unicorn.Uc, cpsr: int) -> list[int]:
    """x13 to x30 of EL3's view of the caller, whose CPSR is `cpsr`: each mode's banked registers.

    An EL3 monitor saves them with the caller's context, and a TEE can read them there.
    """
    values: list[int] = []
    for mode, names in BANKED:
        if mode is None:
            values += [0] * len(names)
            continue
        # A CPSR write switches the banks Unicorn reads.
        uc.reg_write(A.UC_ARM_REG_CPSR, cpsr & ~MODE | mode)
        values += [uc.reg_read(getattr(A, f"UC_ARM_REG_{name}")) for name in names]
    uc.reg_write(A.UC_ARM_REG_CPSR, cpsr)
    return values


def mapped_sections(uc: unicorn.Uc, entry: int) -> tuple[int, int] | None:
    """Where the kernel maps the physical section that holds `entry`, and how far.

    Return the offset from physical to virtual, and the size of the run of
    sections from that section on; None when no section maps it elsewhere.
    """
    if uc.reg_read(CP15, TTBCR) & TTBCR_EAE:
        print("KERNEL| the kernel uses long descriptors, which are not walked")
        return None
    table = uc.reg_read(CP15, TTBR0) & ~(TABLE_SIZE - 1)
    entries = struct.unpack(f"<{TABLE_SIZE // 4}I", uc.mem_read(table, TABLE_SIZE))
    # What each section maps, None for a page table and for a supersection.
    sections = [d & 0xFFF00000 if d & 3 == 2 and not d & 1 << 18 else None for d in entries]
    base = entry & ~(SECTION - 1)
    for i, section in enumerate(sections):
        if section == base and i * SECTION != base:
            n = 1
            while i + n < len(sections) and sections[i + n] == base + n * SECTION:
                n += 1
            return i * SECTION - base, n * SECTION
    return None
