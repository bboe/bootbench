"""A stop that ends a run exactly where a block starts, without a Python hook.

It works on Unicorn's own hook records, so it rests on how Unicorn 2.1.4 lays one
out. `works` checks that before anything relies on it.
"""

import ctypes
import functools
import struct
import threading

import unicorn
import unicorn.arm64_const as A64
from unicorn.unicorn_py3 import unicorn as binding

EMU_STOP = ctypes.cast(binding.uclib.uc_emu_stop, ctypes.c_void_p).value
# A range that covers every address, since it begins past its end, and one no code is at.
EVERYWHERE = (1, 0)
# Unicorn's `uc_hook_add`, called directly so that a hook's callback can be native.
HOOK_ADD = ctypes.cast(
    binding.uclib.uc_hook_add,
    ctypes.CFUNCTYPE(
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_size_t),
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint64,
        ctypes.c_uint64,
    ),
)
# Where a `struct hook` keeps its range in Unicorn 2.1.4.
HOOK_RANGE = 24
NOWHERE = (0xFFFFFFFFFFFFF000, 0xFFFFFFFFFFFFF000)
# Native callbacks: one with no effect on the run, and the stop itself.
NO_EFFECT = ctypes.cast(binding.uclib.uc_arch_supported, ctypes.c_void_p).value

# The begin and end of a hook, in Unicorn's own memory.
type HookRange = ctypes.Array[ctypes.c_uint64]


class BlockStop:
    """A stop that lands where a block starts, asked for from any thread.

    `emu_stop` from another thread can end a run inside a block and leave the PC at
    the block's start, so the next run does the block's first instructions again: a
    load through a register it loaded goes through the value. A stop where a block
    starts is exact, as nothing of the block has run. A Python block hook gives one,
    at about 280 ns a block, so a kernel's CPU-bound work ran 100 times slower than
    the JIT runs it.

    Here two block hooks call native code. One covers every address and calls a
    function that does nothing: Unicorn calls its block helper only in a block that
    some block hook's range covered when the block was translated. The other calls
    `uc_emu_stop`, with a range that covers no address until a stop is asked for.
    The helper reads each range as it runs, though it takes each callback once a
    run. That costs about 40 ns a block. Where `works` says that does not hold, the
    stop is a Python hook.
    """

    @property
    def asked_for(self) -> bool:
        """Whether a stop was asked for since the last `clear`.

        A run that ends early then did not end at a `wfi`.
        """
        return self._asked.is_set()

    def __init__(self, uc: unicorn.Uc) -> None:
        self._asked = threading.Event()
        self._range = add_native(uc) if works() else None
        if self._range is None:
            uc.hook_add(
                unicorn.UC_HOOK_BLOCK, lambda uc, at, size, data: self.asked_for and uc.emu_stop()
            )

    def clear(self) -> None:
        self._asked.clear()
        if self._range is not None:
            self._range[0], self._range[1] = NOWHERE

    def request(self) -> None:
        self._asked.set()
        if self._range is not None:
            self._range[0], self._range[1] = EVERYWHERE


def add_native(uc: unicorn.Uc) -> HookRange | None:
    """Add the two native hooks to `uc`; return the stop hook's range, to widen.

    None when Unicorn refuses a hook, or keeps its range somewhere else.
    """
    handle = ctypes.c_size_t()
    for callback, (begin, end) in ((NO_EFFECT, EVERYWHERE), (EMU_STOP, NOWHERE)):
        if HOOK_ADD(
            uc._uch, ctypes.byref(handle), unicorn.UC_HOOK_BLOCK, callback, None, begin, end
        ):
            return None
    found = hook_range(handle.value)
    return found if tuple(found) == NOWHERE else None


def hook_range(handle: int) -> HookRange:
    """The begin and end of the hook `handle`, which Unicorn reads each time it could call it."""
    return (ctypes.c_uint64 * 2).from_address(handle + HOOK_RANGE)


@functools.cache
def works() -> bool:
    """Whether a stop asked for mid-run lands where the next block starts.

    It runs a CPU of its own, so call it first outside any run: a stop on one
    CPU from inside another's hook can end the outer run too.

    A loop loads once each time round; a read hook asks for the stop at the tenth
    load. The run must end at the loop's start, after ten or eleven times round.
    """
    uc = unicorn.Uc(unicorn.UC_ARCH_ARM64, unicorn.UC_MODE_ARM)
    uc.mem_map(0x1000, 0x1000)
    # loop: ldr x5, [x6]; add x0, x0, #1; cmp x0, x3; b.ne loop; b .
    uc.mem_write(
        0x1000, struct.pack("<5I", 0xF94000C5, 0x91000400, 0xEB03001F, 0x54FFFFA1, 0x14000000)
    )
    uc.reg_write(A64.UC_ARM64_REG_X3, 1000)
    uc.reg_write(A64.UC_ARM64_REG_X6, 0x1800)
    if (stop := add_native(uc)) is None:
        return False
    loads = 0

    def on_load(uc: unicorn.Uc, *_: object) -> None:
        nonlocal loads
        loads += 1
        if loads == 10:
            stop[0], stop[1] = EVERYWHERE

    uc.hook_add(unicorn.UC_HOOK_MEM_READ, on_load, begin=0x1800, end=0x1807)
    uc.emu_start(0x1000, 0x1010)
    return uc.reg_read(A64.UC_ARM64_REG_PC) == 0x1000 and uc.reg_read(A64.UC_ARM64_REG_X0) in (
        10,
        11,
    )
