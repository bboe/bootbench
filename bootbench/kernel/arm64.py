"""A 64-bit kernel, in the CPU that entered it."""

from typing import TYPE_CHECKING, Any

import unicorn
import unicorn.arm64_const as A

from .. import blockstop
from ..printk import Printk
from ..protocols import Attach, Wire
from ..sysregs import CNTFRQ_EL0, CNTVCT_EL0, SYSREG, VBAR_EL1
from . import image as images
from .base import Kernel
from .exceptions64 import Exceptions64
from .mmu import Mmu
from .sites import TIMER_REGS, timer_sites64, unmask_sites64

if TYPE_CHECKING:
    from ..emulator import Cpu

# The end of user space.
USER_END = 1 << 48


class Kernel64(Kernel):
    """The kernel at `entry`, with its device tree at `tree`."""

    def __init__(
        self,
        cpu: "Cpu",
        tree: int,
        entry: int,
        attach: Attach,
        wire: Wire,
    ) -> None:
        uc = cpu.uc
        self.mmu = Mmu(uc)
        super().__init__(
            cpu,
            tree,
            attach,
            Exceptions64(uc, self.mmu),
            count=uc.reg_read(SYSREG, CNTVCT_EL0),
            frequency=uc.reg_read(SYSREG, CNTFRQ_EL0),
        )
        size = images.image_size(bytes(uc.mem_read(entry, images.IMAGE_MAGIC_AT + 4)))
        if not size:
            print("KERNEL| no arm64 Image header with a size: IRQs wait for a slice's end")
        image = bytes(uc.mem_read(entry, size)) if size else b""
        # Both by physical address, which `text_offset` makes virtual.
        self.unmasks = unmask_sites64(image, entry)
        self.timer_sites = timer_sites64(image, entry)
        self.offset: int | None = None
        self.log = Printk(uc, entry, size)
        # The hooks on every MRS and MSR, until `_narrow` replaces them.
        self.sysreg_hooks = [self._hook(reads=True), self._hook(reads=False)]
        self.wire_devices(wire)

    def _hook(self, reads: bool, span: tuple[int, int] = blockstop.EVERYWHERE) -> int:
        """Hook each MRS in `span`, or each MSR, and return the hook."""
        callback, instruction = (
            (self._on_mrs, A.UC_ARM64_INS_MRS) if reads else (self._on_msr, A.UC_ARM64_INS_MSR)
        )
        handle: int = self.uc.hook_add(unicorn.UC_HOOK_INSN, callback, None, *span, instruction)
        return handle

    def _narrow(self) -> None:
        """Hook only the timer's own accesses in the kernel, once its text has virtual addresses.

        A hook on every MRS and MSR calls Python at each one, and a kernel reads
        SP_EL0 for `current` some 70,000 times a second of emulation. The hooks on
        every one shrink to user space, where the vDSO reads the counter. Deleting
        a hook once its blocks are translated crashes Unicorn 2.1.4, and a block
        checks an MRS hook's range when it is translated, so every block is
        translated again.
        """
        ranges = [blockstop.hook_range(handle) for handle in self.sysreg_hooks]
        self.sysreg_hooks = []
        if not blockstop.works() or any(tuple(r) != blockstop.EVERYWHERE for r in ranges):
            return
        for r in ranges:
            r[0], r[1] = 0, USER_END - 1
        offset = self.text_offset()
        for site in self.timer_sites:
            at = site.address + offset
            self._hook(site.reads, (at, at))
        self.uc.ctl_flush_tb()
        print(f"KERNEL| {len(self.timer_sites)} timer accesses hooked in the kernel")

    def _on_mrs(self, uc: unicorn.Uc, reg: int, cp: Any, data: object) -> int:
        """Answer a read of the virtual timer; 0 leaves the instruction to Unicorn."""
        name = TIMER_REGS.get((cp.op0, cp.op1, cp.crn, cp.crm, cp.op2))
        if name is None:
            return 0
        uc.reg_write(reg, self.timer.read(name))
        return 1

    def _on_msr(self, uc: unicorn.Uc, reg: int, cp: Any, data: object) -> int:
        """Take a write to the virtual timer; 0 leaves the instruction to Unicorn."""
        name = TIMER_REGS.get((cp.op0, cp.op1, cp.crn, cp.crm, cp.op2))
        if name is None:
            return 0
        self.timer.write(name, uc.reg_read(reg))
        return 1

    def text_offset(self) -> int:
        """What the kernel adds to a physical address in its text, from its vector base."""
        if (offset := self.offset) is None:
            vectors = self.uc.reg_read(SYSREG, VBAR_EL1)
            offset = self.offset = vectors - self.mmu.physical(vectors)
        return offset

    def unmask_exits(self) -> frozenset[int]:
        return frozenset(at + self.text_offset() for at in self.unmasks)

    def update_hooks(self) -> None:
        # The kernel's vector base is a virtual address once its MMU is on.
        if self.timer_sites and self.sysreg_hooks and self.uc.reg_read(SYSREG, VBAR_EL1) >> 63:
            self._narrow()
