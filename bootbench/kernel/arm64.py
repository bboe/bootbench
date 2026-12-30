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
from .sites import TIMER_REGS, unmask_sites64

if TYPE_CHECKING:
    from ..emulator import Cpu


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
        # By physical address, which `text_offset` makes virtual.
        self.unmasks = unmask_sites64(image, entry)
        self.offset: int | None = None
        self.log = Printk(uc, entry, size)
        self._hook(reads=True)
        self._hook(reads=False)
        self.wire_devices(wire)

    def _hook(self, reads: bool) -> None:
        """Hook each MRS, or each MSR."""
        callback, instruction = (
            (self._on_mrs, A.UC_ARM64_INS_MRS) if reads else (self._on_msr, A.UC_ARM64_INS_MSR)
        )
        self.uc.hook_add(unicorn.UC_HOOK_INSN, callback, None, *blockstop.EVERYWHERE, instruction)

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
