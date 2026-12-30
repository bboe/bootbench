"""The generic timer's virtual timer, and the counter it compares with.

The counter runs at the rate the kernel takes it, `SLOW` times slower than the
host's clock, as Unicorn runs code about that much slower than the part. Else a
wait for work that has a deadline, such as init's wait for its device nodes,
ends before the work does. Each read moves it on, so a delay loop that spins on
it still ends. When the kernel waits for its timer, the counter jumps to the
compare value, so idle time costs nothing.
"""

import time
from typing import Literal

# How many times slower than the host's clock the virtual counter runs, and the
# seconds each read of it adds. A read costs a Python call, so a delay loop that
# spins on the counter has to end in few reads.
SLOW, READ_SECONDS = 50, 50e-6
# The control register: the timer runs, its interrupt is masked, and it is due.
ENABLE, IMASK, ISTATUS = 1, 2, 4

# CNTV_CTL, CNTV_CVAL and CNTV_TVAL, and the counter itself, CNTVCT.
type TimerRegister = Literal["count", "ctl", "cval", "tval"]


class VirtualTimer:
    """The timer, whose counter runs at `rate` ticks a guest second and goes on from `count`."""

    def __init__(self, rate: int, count: int) -> None:
        self.rate = rate
        self.ctl = self.cval = 0
        self.ticks, self.mark = count, time.monotonic()
        self.read_ticks = int(rate * READ_SECONDS)

    def armed(self) -> bool:
        """Whether the timer raises its interrupt once the counter reaches CVAL."""
        return self.ctl & (ENABLE | IMASK) == ENABLE

    def counter(self) -> int:
        return self.ticks + int((time.monotonic() - self.mark) * self.rate / SLOW)

    def due(self) -> bool:
        return self.armed() and self.counter() >= self.cval

    def read(self, name: TimerRegister) -> int:
        if name == "ctl":
            return self.ctl | (ISTATUS if self.due() else 0)
        if name == "tval":
            return self.cval - self.counter() & 0xFFFFFFFF
        if name == "cval":
            return self.cval
        self.ticks += self.read_ticks
        return self.counter()

    def skip_to(self, count: int) -> None:
        """Move the counter on to `count`, unless it is past it."""
        self.ticks += max(0, count - self.counter())

    def write(self, name: TimerRegister, value: int) -> None:
        if name == "ctl":
            self.ctl = value & (ENABLE | IMASK)
        elif name == "tval":
            # TVAL is signed, and counts from now.
            self.cval = self.counter() + (value & 0xFFFFFFFF ^ 0x80000000) - 0x80000000
        elif name == "cval":
            self.cval = value
