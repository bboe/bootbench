"""What the emulator asks of the objects a machine gives it."""

from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from .kernel import Core


class Devices(Protocol):
    """The board around a kernel's core, as the kernel's run drives it."""

    def detach(self) -> None:
        """The run is over."""

    def next_event(self) -> int | None:
        """What the counter reads when a timer of the board's is next due, if one is armed."""
        ...

    def tick(self) -> None:
        """Do the work a device has of its own, between two slices."""

    def tick_timers(self) -> None:
        """Raise the interrupt of each timer that is due."""


class Memory(Protocol):
    """Guest memory, by physical address. A Unicorn CPU fits."""

    def mem_read(self, address: int, size: int) -> bytearray: ...

    def mem_write(self, address: int, data: bytes) -> None: ...


class RegisterModel(Protocol):
    """A device's registers, at offsets from its base.

    A read that answers None leaves the register to whatever else answers it.
    """

    def read(self, offset: int, size: int) -> int | None: ...

    def write(self, offset: int, size: int, value: int) -> None: ...


class Registers(Protocol):
    """A range of device registers, whose accesses the machine answers by their offset."""

    @property
    def size(self) -> int: ...

    @property
    def start(self) -> int: ...

    def read(self, offset: int, size: int) -> int | None: ...

    def write(self, offset: int, size: int, value: int) -> None: ...


# Puts a model on the board: its base, its size and the model.
type Attach = Callable[[int, int, RegisterModel], None]
# Answers an SMC, given the address past it, the CPSR and x0 up as EL3 sees them:
# r0-r3, or None when EL3 did not return.
type Smc = Callable[[int, int, list[int]], list[int] | None]
# Builds the devices of a kernel's board on its core.
type Wire = Callable[["Core"], Devices]
