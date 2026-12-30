"""A kernel's log, read out of its printk ring as the kernel writes it."""

import re
import struct
import time

from .protocols import Memory

# The record a ring is found by.
ANCHOR = b"Kernel command line: "
# A record more than this many ns past the last one read is not taken for a log record.
LAP = 10**13
# After a look for the ring that failed, how many times as long as it took to wait for the next.
REST = 20
# A `struct printk_log`: a timestamp, the record's length, the text's and the
# dictionary's. Two more bytes follow before the text.
HEAD, HEAD_SIZE = struct.Struct("<QHHH"), 16


class Printk:
    """The kernel's printk ring, printed record by record as the kernel writes it.

    A kernel can keep its log off the serial port, so that the ring is the only
    place it goes. The ring is found in the kernel's `size`
    bytes at `entry`, and read from its first record. A record of length 0 sends the
    writer back to the ring's start. With a `size` of 0 there is no ring to read.

    Linux 5.10 replaced this ring with one of another form, which is not found.
    """

    def __init__(self, memory: Memory, entry: int, size: int) -> None:
        self.memory, self.entry, self.size = memory, entry, size
        # Where the ring starts, once found, and where the next record goes.
        self.start: int | None = None
        self.at = 0
        # When to look for the ring again.
        self.look_at = 0.0
        # The timestamp of the last record shown.
        self.last = -1
        # The timestamp at the ring's start when the writer last lapped the reader.
        self.seen: int | None = None

    def _find(self) -> int | None:
        started = time.monotonic()
        if not self.size or started < self.look_at:
            return None
        if (found := find_ring(bytes(self.memory.mem_read(self.entry, self.size)))) is None:
            ended = time.monotonic()
            self.look_at = ended + REST * (ended - started)
            return None
        return self.entry + found

    def _head(self, at: int) -> tuple[int, int, bool]:
        """The timestamp and length of the record at `at`, and whether it looks like one."""
        head = bytes(self.memory.mem_read(at, HEAD_SIZE))
        timestamp, length, _, _ = HEAD.unpack_from(head)
        return timestamp, length, _record_length(head, 0) is not None

    def _resync(self, start: int) -> None:
        """Read on from the ring's start, after the writer lapped the reader.

        The records from the start up to the first older one are the newest lap.
        Those newer than the last one shown are shown; what the lap overwrote is lost.
        """
        at, newest, lost = start, -1, True
        while True:
            timestamp, length, plausible = self._head(at)
            if not plausible or timestamp < newest:
                break
            if timestamp > self.last:
                if lost:
                    print("KLOG| (records lost: the ring lapped its reader)")
                    lost = False
                self._show(at)
            newest = timestamp
            at += length
        self.at = at

    def _show(self, at: int) -> None:
        timestamp, _, text, _ = HEAD.unpack(self.memory.mem_read(at, HEAD.size))
        line = bytes(self.memory.mem_read(at + HEAD_SIZE, text)).decode("latin1")
        print(f"KLOG| [{timestamp // 1000000000:5d}.{timestamp // 1000 % 1000000:06d}] {line}")
        self.last = timestamp

    def poll(self) -> None:
        """Print each record the kernel wrote since the last poll."""
        if self.start is None:
            if (found := self._find()) is None:
                return
            self.start = self.at = found
        while True:
            timestamp, length, plausible = self._head(self.at)
            if length == 0:
                if self.at == self.start or self._head(self.start)[0] <= self.last:
                    return  # nothing written past here yet
                self.at = self.start
            elif plausible and self.last <= timestamp < self.last + LAP:
                self._show(self.at)
                self.at += length
            elif plausible and timestamp < self.last:
                return  # a record of the ring's last lap: nothing new
            else:
                # The writer lapped the reader and left it mid-record. Nothing is
                # new until the record at the ring's start changes.
                if (first := self._head(self.start)[0]) != self.seen:
                    self.seen = first
                    self._resync(self.start)
                return


def _record_around(image: bytes, start: int, end: int) -> int | None:
    """Where the record whose text holds `start`-`end` begins, or None.

    The text can carry a prefix, such as a vendor's CPU and task, so the header is
    looked for up to 64 bytes before the words.
    """
    for at in range((start - HEAD_SIZE) & ~3, start - 84, -4):
        if _record_length(image, at) is not None:
            _, _, text, _ = HEAD.unpack_from(image, at)
            if at + HEAD_SIZE + text >= end:
                return at
    return None


def _record_before(image: bytes, at: int) -> int | None:
    """Where the record that ends at `at` begins, or None."""
    for before in range(at - HEAD_SIZE, max(at - 0x400, 0), -4):
        if _record_length(image, before) == at - before:
            return before
    return None


def _record_length(data: bytes, at: int) -> int | None:
    """The length of a plausible record at `at`, or None."""
    _, length, text, dictionary = HEAD.unpack_from(data, at)
    if HEAD_SIZE + text + dictionary <= length < 0x400 and length % 4 == 0 and text:
        return length
    return None


def find_ring(image: bytes) -> int | None:
    """Where the ring starts in a kernel's memory: its first record's offset, or None.

    It finds the record that gives the command line, then walks back to the first.
    """
    for anchor in re.finditer(re.escape(ANCHOR), image):
        at = _record_around(image, anchor.start(), anchor.end())
        if at is not None:
            while (before := _record_before(image, at)) is not None:
                at = before
            return at
    return None
