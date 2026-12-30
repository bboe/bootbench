"""A kernel, and what it needs of an ARM core to keep running.

A kernel sleeps in `wfi` until its timer interrupt arrives. Unicorn has no
interrupt controller, and it drops writes to the generic timer's control
register, so both are modeled here: the virtual timer, and a GICv2 at the
addresses the kernel's device tree gives. The machine adds the devices of its board.

`base.py` runs a kernel from slice to slice on those models, and `arm64.py` is the
CPU it runs on.
"""

from .. import blockstop
from .aarch32 import Aarch32
from .arm64 import Kernel64
from .base import SLICE, Core, Kernel

__all__ = ["SLICE", "Core", "Kernel", "Kernel64", "self_test"]


def self_test() -> None:
    """Check how Unicorn lays out what the kernels reach into, once for the process.

    Each check runs a CPU of its own, and a run inside another CPU's hook can end
    the outer run too. So `emulator.Cpu` calls this before a run whose hook can build a kernel.
    """
    blockstop.works()
    Aarch32.works()
