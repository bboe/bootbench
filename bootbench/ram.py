"""A stage's DRAM and SRAM as the stage above it finds them: shared or copied."""

import ctypes
import dataclasses
import mmap
from collections.abc import Iterable

import unicorn

from .protocols import Memory

# How much memory `copy` moves at a time.
COPY = 0x1000000

type Region = tuple[int, int]


@dataclasses.dataclass(frozen=True)
class SharedRam:
    """Host memory that the CPUs of one boot map their DRAM on.

    Each CPU that maps it keeps it, by its region, in its `shared_ram`. That is how the
    next stage finds it, and what holds the memory while a CPU still uses it.
    """

    region: Region
    memory: mmap.mmap


def _copy_range(below: Memory, uc: Memory, start: int, end: int) -> None:
    for at in range(start, end, COPY):
        # A write of what is there already would still commit all of a board's RAM.
        size = min(COPY, end - at)
        if (chunk := bytes(below.mem_read(at, size))) != bytes(uc.mem_read(at, size)):
            uc.mem_write(at, chunk)


def _shared_ram(uc: unicorn.Uc | None) -> dict[Region, SharedRam]:
    return getattr(uc, "shared_ram", {})


def copy(below: unicorn.Uc, uc: unicorn.Uc, regions: Iterable[Region]) -> None:
    """Copy what `below` holds in each `(start, size)` region into `uc`.

    This is how a stage starts on the memory the stage below left. Only what both
    instances map is copied, and DRAM the two share is not.
    """
    ours, theirs = _shared_ram(uc), _shared_ram(below)
    for start, size in regions:
        if (shared := ours.get((start, size))) is not None and shared is theirs.get((start, size)):
            continue
        for begin, end, _ in below.mem_regions():
            for lo, hi, _ in uc.mem_regions():
                _copy_range(below, uc, max(begin, lo, start), min(end + 1, hi + 1, start + size))


def map_ram(uc: unicorn.Uc, start: int, size: int, below: unicorn.Uc | None = None) -> None:
    """Map DRAM in `uc` on the host memory the CPU `below` maps it on, or on new memory.

    The stages of one boot each hand DRAM to the next. A copy of it would
    read every page, so a boot of several stages would hold all of it once for each.
    Shared, it needs no copy, and `copy` leaves it out.
    """
    region = (start, size)
    shared = _shared_ram(below).get(region) or SharedRam(region, mmap.mmap(-1, size))
    pointer = ctypes.addressof(ctypes.c_char.from_buffer(shared.memory))
    uc.mem_map_ptr(start, size, unicorn.UC_PROT_ALL, pointer)
    kept = _shared_ram(uc) | {region: shared}
    uc.shared_ram = kept  # pyright: ignore[reportAttributeAccessIssue]


def share(
    sources: Iterable[unicorn.Uc], other: unicorn.Uc, uc: unicorn.Uc, region: Region
) -> ctypes.Array[ctypes.c_char]:
    """Map `region` in `other` and `uc` onto one block of host memory, filled from `sources`.

    Each source's bytes are laid over the one before.

    `other` maps it already, and gives it up for the shared block. Return the block,
    which must outlive both mappings.
    """
    start, size = region
    block = (ctypes.c_char * size)()
    base = ctypes.addressof(block)
    for source in sources:
        for begin, end, _ in source.mem_regions():
            lo, hi = max(begin, start), min(end + 1, start + size)
            for at in range(lo, hi, COPY):
                data = bytes(source.mem_read(at, min(COPY, hi - at)))
                ctypes.memmove(base + at - start, data, len(data))
    other.mem_unmap(start, size)
    other.mem_map_ptr(start, size, unicorn.UC_PROT_ALL, base)
    uc.mem_map_ptr(start, size, unicorn.UC_PROT_ALL, base)
    return block
