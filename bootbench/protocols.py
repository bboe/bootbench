"""What the emulator asks of the objects a machine gives it."""

from typing import Protocol


class Registers(Protocol):
    """A range of device registers, whose accesses the machine answers by their offset."""

    @property
    def size(self) -> int: ...

    @property
    def start(self) -> int: ...

    def read(self, offset: int, size: int) -> int | None: ...

    def write(self, offset: int, size: int, value: int) -> None: ...
