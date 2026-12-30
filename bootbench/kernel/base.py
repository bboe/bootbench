"""What a kernel needs to run on Unicorn, whichever CPU it runs on.

A kernel runs in slices. Between two of them its devices do their work, the
timers raise what is due, and a pending IRQ is taken, or waits for the kernel to
unmask it.
"""

import abc
import dataclasses
import struct
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

from .. import fdt
from ..printk import Printk
from ..protocols import Attach, Devices, Memory, Wire
from . import gic
from .timer import VirtualTimer

if TYPE_CHECKING:
    from ..emulator import Cpu

# How long a kernel runs between chances for its timer to interrupt it, in seconds.
SLICE = 0.02
# The virtual timer's place among the four interrupts an `arm,armv8-timer` node lists.
VIRT = 2


@dataclasses.dataclass(frozen=True)
class Core:
    """What the devices need of the core they are wired to."""

    # Its memory, as a device's DMA reaches it.
    memory: "Cpu"
    # The nodes of the device tree the kernel was given.
    nodes: fdt.Tree
    pc: Callable[[], int]
    # Ends the run, as the board's own reset does.
    reset: Callable[[], None]
    # Drives the interrupt whose ID it is given.
    signal: Callable[[int, bool], None]
    # Ends the slice that runs now.
    stop: Callable[[], None]
    timer: VirtualTimer


class Exceptions(Protocol):
    """What takes a CPU into the kernel's vectors."""

    def deliver(self, intno: int) -> bool:
        """Enter the synchronous exception Unicorn reported; False for one not modeled."""
        ...

    def masked(self) -> bool:
        """Whether the CPU has IRQs masked."""
        ...

    def pc(self) -> int: ...

    def take_irq(self) -> None:
        """Enter the kernel's IRQ vector."""


class Kernel(abc.ABC):
    """The GIC, the virtual timer and the devices of the kernel whose device tree is at `tree`.

    `attach` puts the GIC on the board. `frequency` and `count` are what Unicorn's own
    counter runs at and has reached. A subclass calls `wire_devices` last, once it can
    answer for its CPU.
    """

    devices: Devices
    log: Printk
    slice = SLICE

    def __init__(
        self,
        cpu: "Cpu",
        tree: int,
        attach: Attach,
        exceptions: Exceptions,
        *,
        count: int,
        frequency: int,
    ) -> None:
        self.cpu, self.uc, self.exceptions = cpu, cpu.uc, exceptions
        self.nodes = one_core_nodes(cpu, tree)
        gic_node = self.nodes.first(b"gic")
        if gic_node is None:
            raise ValueError("the kernel's device tree names no GIC")
        compatible = b"arm,armv8-timer"
        timer_node = next(
            (n for n in self.nodes.values() if n.get("compatible", b"").startswith(compatible)),
            None,
        )
        if timer_node is None:
            raise ValueError(f"the kernel's device tree names no {compatible.decode()}")
        distributor, cpu_interface = gic_node.base(), gic_node.base(1)
        self.timer_irq = gic.PPI_BASE + timer_node.cells("interrupts")[3 * VIRT + 1]
        print(
            f"KERNEL| device tree at {tree:#x}: GIC {distributor:#x} and {cpu_interface:#x}, "
            f"virtual timer IRQ {self.timer_irq}"
        )
        # The counter's rate as the kernel takes it: the timer node's, else CNTFRQ.
        if "clock-frequency" in timer_node:
            frequency = timer_node.cells("clock-frequency")[0]
        # The count goes on from where the code before the kernel left Unicorn's.
        self.timer = VirtualTimer(frequency, count)
        self.gic = gic.Gic()
        attach(distributor, gic.SIZE, self.gic.distributor)
        attach(cpu_interface, gic.SIZE, self.gic.cpu_interface)
        # Ends a slice where a block starts.
        self.stop = cpu.block_stop
        # Where the kernel can unmask IRQs, by virtual address, while an IRQ waits.
        self.exits: frozenset[int] = frozenset()
        self.irqs = 0
        # Whether the run ended at the board's reset.
        self.reset = False

    def _on_reset(self) -> None:
        """End the run at the board's reset: a reboot or a panic."""
        self.reset = True
        self.stop.request()

    def _raise_lines(self) -> None:
        """Let the timers raise what is due, and make each line held high pending."""
        self.devices.tick_timers()
        self.gic.latch()

    def _skip_to_event(self) -> bool:
        """Move the counter on to the next timer's event; False when no timer is armed.

        The CPU's own timer, or a timer of the board's, which a kernel wakes by when it
        stops its CPU's timer in deep idle.
        """
        events = [self.timer.cval] if self.timer.armed() else []
        if (at := self.devices.next_event()) is not None:
            events.append(at)
        if not events:
            return False
        self.timer.skip_to(min(events))
        return True

    def deliver(self, intno: int) -> bool:
        """Deliver an exception Unicorn reported instead of taking it; False for one not modeled."""
        return self.exceptions.deliver(intno)

    def detach(self) -> None:
        """Tell the devices that the run is over."""
        self.devices.detach()

    def poll_log(self) -> None:
        """Print what the kernel has logged since the last time."""
        self.log.poll()

    def resume(self, idle: bool) -> bool:
        """Make the run go on after a stop; False when nothing ever could.

        `idle` says the kernel stopped before its slice ended, at a `wfi`. Then,
        with no IRQ pending, the counter jumps to the timer's compare value. An
        IRQ that finds I masked waits for the kernel to unmask it, as on the
        core: each place that can unmask it is an exit until the IRQ is taken.
        """
        self.log.poll()
        if self.reset:
            return False
        self.update_hooks()
        self.devices.tick()
        self._raise_lines()
        if self.exceptions.pc() in self.exits or self.gic.waiting() or self.stop.asked_for:
            idle = False
        if idle:
            if not self._skip_to_event():
                print("KERNEL| idle with no timer armed")
                return False
            self._raise_lines()
        if self.timer.due():
            self.gic.pend(self.timer_irq)
        else:
            self.gic.drive(self.timer_irq, False)
        armed: frozenset[int] = frozenset()
        if self.gic.signals():
            if self.exceptions.masked():
                armed = self.unmask_exits()
            else:
                self.exceptions.take_irq()
                self.irqs += 1
        # A run that begins at an exit ends there at once: an unmask that left I
        # set is run past.
        self.exits = armed - {self.exceptions.pc()}
        return True

    def signal(self, irq: int, level: bool) -> None:
        """Hold the interrupt `irq` high or let it go, for a device model.

        A line raised ends the slice, so the IRQ is taken soon after.
        """
        self.gic.drive(irq, level)
        if level:
            self.stop.request()

    @abc.abstractmethod
    def unmask_exits(self) -> frozenset[int]:
        """The virtual address past each instruction that can unmask IRQs."""

    @abc.abstractmethod
    def update_hooks(self) -> None:
        """Change what is hooked, as the kernel's progress calls for.

        A hook added or deleted inside a hook disturbs Unicorn's run: a 32-bit
        kernel's first fetch with its MMU on aborted. So hooks change here,
        between slices.
        """

    def wake(self) -> bool:
        """Wait, with the core powered down, for what wakes it; False when nothing can.

        A line a device holds high wakes it at once, enabled at the GIC or not: a
        kernel can mask every IRQ at the GIC before deep idle, and the power
        controller wakes the core by the line itself. The kernel unmasks them
        again once it runs. Otherwise the next timer event wakes it, and the
        counter jumps to it, as for a `wfi`.
        """
        self.log.poll()
        self.devices.tick_timers()
        if self.gic.lines:
            return True
        if not self._skip_to_event():
            print(
                f"KERNEL| the core powered down with no timer armed: "
                f"CTL {self.timer.ctl:#x}, lines {sorted(self.gic.lines)}"
            )
            return False
        self.devices.tick_timers()
        return True

    def wire_devices(self, wire: Wire) -> None:
        """Have the machine put the devices that the kernel's tree names on this core."""
        self.devices = wire(
            Core(
                memory=self.cpu,
                nodes=self.nodes,
                pc=self.exceptions.pc,
                reset=self._on_reset,
                signal=self.signal,
                stop=self.stop.request,
                timer=self.timer,
            )
        )


def one_core_nodes(memory: Memory, tree: int) -> fdt.Tree:
    """Cut the device tree at `tree` to one CPU, in memory too, and return its nodes."""
    (size,) = struct.unpack(">I", memory.mem_read(tree + 4, 4))
    blob = fdt.one_core(bytes(memory.mem_read(tree, size)))
    memory.mem_write(tree, blob)
    return fdt.nodes(blob)
