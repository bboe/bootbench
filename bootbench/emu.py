"""Run Unicorn until the budget ends, a hook stops it, or the code parks.

Code parks on a branch to itself, as a boot ROM does when it gives up. Nothing
delivers an interrupt to such a loop, so nothing ever leaves it, and a run that
waited for its budget there would only spend time. Each such instruction in the
code that a caller names is a Unicorn exit, which is checked when a block is
translated, so it costs nothing per instruction. A run is never stopped and
started again: Unicorn does not resume a run exactly. A stop can land just past a
load or store with the PC still at it. A kernel, which must be stopped for its
timer, stops at a block's start instead, through `blockstop.BlockStop`.
"""

import contextlib
import enum
import gc
import math
import re
import threading
import time
from collections.abc import Callable, Generator, Iterable
from types import FrameType, TracebackType
from typing import NamedTuple, Self

import unicorn
import unicorn.arm64_const as A64
import unicorn.arm_const as A

from .cpu import THUMB

# How long a timer waits for a run to end before it asks for the stop again, in seconds.
ASK_AGAIN = 0.001
# The stop of the run in progress.
CURRENT: list[Callable[[], None]] = []
# Set by `interrupt`: every run ends at once, so its caller can still write what it
# was asked to.
INTERRUPTED = threading.Event()
# An address no code is at, for a 32-bit run with nowhere to stop.
NOWHERE = 0xFFFFFFFF
# `b .` in each instruction set, with the alignment it is found at.
TO_SELF = {
    "arm": (b"\xfe\xff\xff\xea", 4),
    "arm64": (b"\x00\x00\x00\x14", 4),
    "thumb": (b"\xfe\xe7", 2),
}

# The parks found in each range of code, with the bytes that were searched.
type Searched = dict[tuple[int, int], tuple[bytearray, set[int]]]


class _Guard:
    """Stops one run, after `seconds` or when `interrupt` asks, and never the next one.

    Unicorn's own timeout can miss a guest that spins in one block, as an AArch64
    kernel does, so a timer stops the run too. `cancel` cannot stop a timer that has
    already fired, so a stop that comes late would land in the caller's next run and
    end it before it starts. The lock lets the timer stop only this run.

    `uc_emu_start` forgets a stop that came just before it, and then the run would
    never end. So the timer asks again until the run has ended.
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
            self.ended.set()
        if self.timer is not None:
            self.timer.cancel()

    def __init__(self, seconds: float, stop: Callable[[], None]) -> None:
        self.ended = threading.Event()
        self.lock: threading.Lock = threading.Lock()
        self.stop = stop
        self.timer: threading.Timer | None = (
            threading.Timer(seconds, self._time_out) if seconds else None
        )

    def _time_out(self) -> None:
        while not self.ended.is_set():
            self.expire()
            self.ended.wait(ASK_AGAIN)

    def expire(self) -> None:
        with self.lock:
            if not self.ended.is_set():
                self.stop()


class Deadline:
    """A run's budget of wall clock, which a caller spends in slices. 0 is no limit."""

    def __init__(self, seconds: float) -> None:
        check_seconds(seconds)
        self.seconds = seconds
        self.end = time.monotonic() + seconds if seconds else None

    def left(self) -> float:
        # Never 0 or less: Unicorn reads the timeout as unsigned, so a negative one
        # would never end.
        return max(self.end - time.monotonic(), 0.001) if self.end else self.seconds

    def over(self) -> bool:
        return self.end is not None and time.monotonic() >= self.end

    def slice(self, length: float) -> float:
        """The next slice: `length`, or what is left when that is less."""
        return min(length, self.left()) if self.end else length


class End(enum.Enum):
    """What ended a run."""

    FAULTED = enum.auto()  # an error of the CPU: `emulator.Cpu.run`
    INTERRUPTED = enum.auto()  # `interrupt`
    MISREAD = enum.auto()  # the bytes of a branch to itself, in the other instruction set
    PARKED = enum.auto()  # a branch to itself
    REACHED = enum.auto()  # the address it was to run to
    STOPPED = enum.auto()  # its budget, a hook, or a `wfi`: a caller can run it on


class Outcome(NamedTuple):
    """Why a run ended, and where. `text` says it in words."""

    end: End
    pc: int
    text: str
    # A stop at a block's start ended it, so a run from `resume` goes on exactly.
    cut: bool = False
    # What to begin the next run at: `pc`, with bit 0 set in Thumb.
    resume: int = 0

    @property
    def parked(self) -> bool:
        """Whether the run ended at a branch to itself."""
        return self.end is End.PARKED

    @property
    def reached(self) -> bool:
        """Whether the run got to the address it was to run to."""
        return self.end is End.REACHED

    @property
    def stopped(self) -> bool:
        """Whether its budget, a hook or a `wfi` ended it, so that it can go on."""
        return self.end is End.STOPPED

    def __str__(self) -> str:
        return self.text


def _find_parks(uc: unicorn.Uc, code: Iterable[tuple[int, int]], searched: Searched) -> set[int]:
    """Where an instruction in `code` would branch to itself, in any mode of the CPU.

    Code whose bytes are as `searched` has them is not searched again, or a caller that
    runs in short slices would pay for the search in each one.
    """
    parks: set[int] = set()
    for start, length in code:
        data: bytearray = uc.mem_read(start, length)
        known = searched.get((start, length))
        if known is None or known[0] != data:
            known = searched[start, length] = (data, _parks_in(data, start, _is_arm64(uc)))
        parks |= known[1]
    return parks


def _is_arm64(uc: unicorn.Uc) -> bool:
    return uc.ctl_get_arch() == unicorn.UC_ARCH_ARM64


def _parked(uc: unicorn.Uc, pc: int) -> bool:
    """Whether the instruction at `pc`, in the mode the CPU is in, branches to itself."""
    if _is_arm64(uc):
        mode = "arm64"
    else:
        mode = "thumb" if uc.reg_read(A.UC_ARM_REG_CPSR) & THUMB else "arm"
    word, _ = TO_SELF[mode]
    return bytes(uc.mem_read(pc, len(word))) == word


def _parks_in(data: bytearray, start: int, arm64: bool) -> set[int]:
    parks: set[int] = set()
    for mode in ("arm64",) if arm64 else ("arm", "thumb"):
        word, align = TO_SELF[mode]
        found = (start + m.start() for m in re.finditer(re.escape(word), data))
        parks.update(at for at in found if at % align == 0)
    return parks


def _pc(uc: unicorn.Uc) -> int:
    pc: int = uc.reg_read(A64.UC_ARM64_REG_PC if _is_arm64(uc) else A.UC_ARM_REG_PC)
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


def check_seconds(seconds: float) -> None:
    """Refuse a budget that Unicorn would take as one without end."""
    if not 0 <= seconds < math.inf:
        raise ValueError(f"{seconds} seconds: not a length of time")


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
    code: Iterable[tuple[int, int]],
    stop: Callable[[], None] | None = None,
    exits: Iterable[int] = (),
    taken: int | None = None,
    searched: Searched | None = None,
) -> Outcome:
    """Run from `begin` to `until`; return why the run ended, or raise Unicorn's error.

    `code` is `(address, length)` ranges to find parking instructions in. `stop`
    is what the timer calls in place of `emu_stop`, for a caller that runs on
    after the stop: see `blockstop.BlockStop`. `exits` are more addresses to
    stop at, as `kernel.Kernel.exits` are. `taken` is an address where a hook gives the
    CPU to other code, so a branch to itself there does not end the run.
    `searched` keeps what was found in `code` from one run of a CPU to its next.
    """
    parks = _find_parks(uc, code, {} if searched is None else searched) - {taken}
    stops = parks | {until} | set(exits)
    uc.ctl_exits_enabled(True)
    # Unicorn checks for an exit when it translates a block, so a block translated
    # while the exit was not set runs past it.
    for at in stops - set(uc.ctl_get_exits()):
        uc.ctl_remove_cache(at, at + 4)
    uc.ctl_set_exits(sorted(stops))
    started = time.monotonic()
    timeout = 0 if stop else int(seconds * 1_000_000)
    with _Guard(seconds, stop or uc.emu_stop), _uncollected():
        # Asked here, where an `interrupt` on another thread that comes later finds the run.
        if INTERRUPTED.is_set():
            return Outcome(End.INTERRUPTED, begin, "interrupted")
        uc.emu_start(begin, until, count=count, timeout=timeout)
    took, pc = time.monotonic() - started, _pc(uc)
    if INTERRUPTED.is_set():
        return Outcome(End.INTERRUPTED, pc, "interrupted")
    if pc in parks:
        if _parked(uc, pc):
            return Outcome(End.PARKED, pc, f"parked at {pc:#x}: a branch to itself")
        # The bytes match in the other instruction set. Resuming is not exact, so
        # the run ends and says so.
        text = f"stopped at {pc:#x}, whose bytes read as a branch to itself in the other mode"
        return Outcome(End.MISREAD, pc, text)
    if pc == until:
        return Outcome(End.REACHED, pc, f"reached {until:#x}")
    if count:
        return Outcome(End.STOPPED, pc, "stopped after count")
    # Unicorn also ends a run at a `wfi` when no interrupt is pending.
    early = "" if took >= seconds else ", by a hook or at a wfi nothing wakes"
    return Outcome(End.STOPPED, pc, f"stopped after {took:.1f} s{early}")
