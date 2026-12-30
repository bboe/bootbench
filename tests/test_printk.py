import pytest

from bootbench import printk
from bootbench.printk import HEAD, HEAD_SIZE, Printk

ENTRY, SIZE, RING = 0x8000, 0x1000, 0x800
SECOND = 1_000_000_000


class Kernel:
    """A kernel's memory, with a printk ring that a test writes records to."""

    def __init__(self):
        self.memory = bytearray(SIZE)
        self.at = RING

    def log(self, ms, text):
        length = -(-(HEAD_SIZE + len(text)) // 4) * 4
        record = HEAD.pack(ms * 1_000_000, length, len(text), 0).ljust(HEAD_SIZE, b"\0")
        self.memory[self.at : self.at + length] = (record + text.encode()).ljust(length, b"\0")
        self.at += length

    def mem_read(self, address, size):
        return self.memory[address - ENTRY : address - ENTRY + size]

    def wrap(self):
        """Send the writer back to the ring's start."""
        self.memory[self.at : self.at + HEAD_SIZE] = bytes(HEAD_SIZE)
        self.at = RING


@pytest.fixture
def kernel():
    kernel = Kernel()
    kernel.log(0, "Booting Linux")
    kernel.log(0, "[0: swapper]Kernel command line: quiet")
    return kernel


@pytest.fixture
def poll(kernel, capsys):
    """Poll the log, and return the lines it printed."""
    log = Printk(kernel, ENTRY, SIZE)

    def poll():
        log.poll()
        return capsys.readouterr().out.splitlines()

    return poll


def test_a_lapped_reader_says_so_and_goes_on_from_the_start(kernel, poll):
    poll()
    kernel.log(1000, "never read")
    lapped = kernel.at
    kernel.wrap()
    for n in range(3):
        kernel.log(2000 + n, f"a new line, longer than those it replaces: {n}")
    assert kernel.at > lapped
    assert poll() == [
        "KLOG| (records lost: the ring lapped its reader)",
        *(
            f"KLOG| [    2.{n:03d}000] a new line, longer than those it replaces: {n}"
            for n in range(3)
        ),
    ]
    assert poll() == []


def test_a_look_for_a_ring_that_is_not_there_is_not_repeated_at_once(monkeypatch):
    looks = []
    monkeypatch.setattr(printk, "find_ring", looks.append)
    monkeypatch.setattr(printk.time, "monotonic", iter([0, 1, 20, 21.5, 23]).__next__)
    log = Printk(Kernel(), ENTRY, SIZE)
    for _ in range(3):  # at 0 s, for a second, then at 20 s and at 21.5 s
        log.poll()
    assert len(looks) == 2


def test_each_poll_prints_only_what_is_new(kernel, poll):
    poll()
    assert poll() == []
    kernel.log(1234, "usb: ready")
    assert poll() == ["KLOG| [    1.234000] usb: ready"]


def test_nothing_is_printed_before_the_command_line_is_logged(capsys):
    kernel = Kernel()
    kernel.log(0, "Booting Linux")
    Printk(kernel, ENTRY, SIZE).poll()
    assert capsys.readouterr().out == ""


def test_the_command_line_elsewhere_in_the_image_is_not_a_record(kernel, poll):
    kernel.memory[0x200:0x215] = b"Kernel command line: "
    assert len(poll()) == 2


def test_the_log_is_read_from_its_first_record(poll):
    assert poll() == [
        "KLOG| [    0.000000] Booting Linux",
        "KLOG| [    0.000000] [0: swapper]Kernel command line: quiet",
    ]


def test_the_reader_follows_the_writer_back_to_the_start(kernel, poll):
    poll()
    kernel.wrap()
    kernel.log(2000, "Second lap")
    assert poll() == ["KLOG| [    2.000000] Second lap"]


def test_with_no_size_there_is_no_ring(kernel, capsys):
    Printk(kernel, ENTRY, 0).poll()
    assert capsys.readouterr().out == ""
