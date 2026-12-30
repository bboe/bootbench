"""Run Unicorn until the budget ends or a hook stops it.

A run is never stopped and started again: Unicorn does not resume a run exactly. A
stop can land just past a load or store with the PC still at it.
"""

import contextlib
import enum
import gc
import threading
import time
from collections.abc import Callable, Generator
from types import FrameType, TracebackType
from typing import NamedTuple, Self

import unicorn
import unicorn.arm_const as A

# The stop of the run in progress.
CURRENT: list[Callable[[], None]] = []
# Set by `interrupt`: every run ends at once, so its caller can still write what it
# was asked to.
INTERRUPTED = threading.Event()
# An address no code is at, for a 32-bit run with nowhere to stop.
NOWHERE = 0xFFFFFFFF


class _Guard:
    """Stops one run, after `seconds` or when `interrupt` asks, and never the next one.

    Unicorn's own timeout can miss a guest that spins in one block, so a timer stops
    the run too. `cancel` cannot stop a timer that has already fired, so a stop that
    comes late would land in the caller's next run and end it before it starts. The
    lock lets the timer stop only this run.
    """

    def __enter__(self) -> Self:
        if self.timer is not None:
            self.timer.start()
        CURRENT.append(self.expire)
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        CURRENT.remove(self.expire)
        with self.lock:
            self.live = False
        if self.timer is not None:
            self.timer.cancel()

    def __init__(self, seconds: float, stop: Callable[[], None]) -> None:
        self.live = True
        self.lock: threading.Lock = threading.Lock()
        self.stop = stop
        self.timer: threading.Timer | None = (
            threading.Timer(seconds, self.expire) if seconds else None
        )

    def expire(self) -> None:
        with self.lock:
            if self.live:
                self.stop()


class End(enum.Enum):
    """What ended a run."""

    INTERRUPTED = enum.auto()  # `interrupt`
    REACHED = enum.auto()  # the address it was to run to
    STOPPED = enum.auto()  # its budget, a hook, or a `wfi`: a caller can run it on


class Outcome(NamedTuple):
    """Why a run ended, and where. `text` says it in words."""

    end: End
    pc: int
    text: str

    def __str__(self) -> str:
        return self.text


def _pc(uc: unicorn.Uc) -> int:
    pc: int = uc.reg_read(A.UC_ARM_REG_PC)
    return pc


@contextlib.contextmanager
def _uncollected() -> Generator[None]:
    """Keep the garbage collector from freeing another CPU while one runs.

    Apple silicon write-protects the JIT's memory by thread. Unicorn turns that on
    when it closes a CPU, and the CPU that runs does not learn of it, so its next
    write to translated code crashes.
    """
    collects = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if collects:
            gc.enable()


def interrupt(signum: int | None, frame: FrameType | None) -> None:
    """A SIGINT handler. An exception raised in a hook would be lost in ctypes."""
    INTERRUPTED.set()
    for stop in list(CURRENT):
        stop()


def run(
    uc: unicorn.Uc,
    begin: int,
    until: int,
    seconds: float,
    count: int,
) -> Outcome:
    """Run from `begin` to `until`; return why the run ended, or raise Unicorn's error."""
    started = time.monotonic()
    with _Guard(seconds, uc.emu_stop), _uncollected():
        # Asked here, where an `interrupt` on another thread that comes later finds the run.
        if INTERRUPTED.is_set():
            return Outcome(End.INTERRUPTED, begin, "interrupted")
        uc.emu_start(begin, until, count=count, timeout=int(seconds * 1_000_000))
    took, pc = time.monotonic() - started, _pc(uc)
    if INTERRUPTED.is_set():
        return Outcome(End.INTERRUPTED, pc, "interrupted")
    if pc == until:
        return Outcome(End.REACHED, pc, f"reached {until:#x}")
    if count:
        return Outcome(End.STOPPED, pc, "stopped after count")
    # Unicorn also ends a run at a `wfi` when no interrupt is pending.
    early = "" if took >= seconds else ", by a hook or at a wfi nothing wakes"
    return Outcome(End.STOPPED, pc, f"stopped after {took:.1f} s{early}")
