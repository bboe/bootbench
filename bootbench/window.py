"""How a CPU maps a range of registers."""

import unicorn

from .protocols import Registers


def map_window(uc: unicorn.Uc, window: Registers) -> None:
    """Have `window` answer each access that `uc` makes in its range.

    A read or write hook anywhere in a CPU sends every load and store it makes through
    Unicorn's slow path, and a kernel's memory-bound work ran at about half speed that
    way. A window mapped with `mmio_map` costs nothing outside itself. More than one CPU
    can map the same window. A read that answers None reads 0.
    """
    uc.mmio_map(
        window.start,
        window.size,
        lambda uc, offset, size, data: window.read(offset, size) or 0,
        None,
        lambda uc, offset, size, value, data: window.write(offset, size, value),
        None,
    )
