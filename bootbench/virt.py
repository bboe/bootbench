"""A made-up board that runs a stock 64-bit Linux kernel: one CPU, a UART and memory.

    bootbench run --machine bootbench.virt kernel=vmlinuz initrd=initramfs

It is the smallest machine that is of use, and so the example of how to write one.
"""

import struct
import time
import zlib
from collections.abc import Mapping, Sequence
from pathlib import Path

from . import fdt
from .emulator import Cpu, Emulator, Trap
from .kernel import Core
from .kernel.gic import SPI_BASE
from .kernel.image import image_size
from .protocols import RegisterModel

RAM, RAM_SIZE = 0x40000000, 0x20000000
# The kernel goes at the start of RAM, clear of these.
TREE, INITRD = RAM + 0xF000000, RAM + 0x10000000
MMIO, MMIO_SIZE = 0x08000000, 0x200000
DISTRIBUTOR, CPU_INTERFACE, UART = MMIO, MMIO + 0x10000, MMIO + 0x20000
UART_SIZE = 0x1000
# The UART's place among the shared interrupts, and the ID that gives it.
UART_SPI, UART_IRQ = 5, SPI_BASE + 5
# The rate of the counter, in Hz.
RATE = 62_500_000
# The PSCI calls that end a run, and the answer to any call not modeled.
SYSTEM_OFF, SYSTEM_RESET, NOT_SUPPORTED = 0x84000008, 0x84000009, 0xFFFFFFFFFFFFFFFF
PSCI_VERSION, PSCI_1_0 = 0x84000000, 0x10000

OPTIONS = {
    "append": "words for the kernel's command line, in place of `earlycon`",
    "budget": "how many seconds of wall clock to run for: 60, unless given. 0 is no limit",
    "initrd": "the initial RAM disk",
    "kernel": "an arm64 Linux kernel: an Image, or one compressed with gzip",
}


class Board:
    """The registers, and which model answers each. It has no timer of its own."""

    size, start = MMIO_SIZE, MMIO

    def __init__(self) -> None:
        self.models: list[tuple[int, int, RegisterModel]] = []
        self.uart = Uart()
        self.attach(UART, UART_SIZE, self.uart)

    def attach(self, base: int, size: int, model: RegisterModel) -> None:
        self.models.append((base - MMIO, size, model))

    def detach(self) -> None:
        self.uart.flush()

    def next_event(self) -> int | None:
        return None

    def read(self, offset: int, size: int) -> int | None:
        for base, length, model in self.models:
            if base <= offset < base + length:
                return model.read(offset - base, size)
        return None

    def tick(self) -> None:
        """The UART works as it is written to."""

    def tick_timers(self) -> None:
        """There are none."""

    def wire(self, core: Core) -> "Board":
        self.uart.core = core
        return self

    def write(self, offset: int, size: int, value: int) -> None:
        for base, length, model in self.models:
            if base <= offset < base + length:
                model.write(offset - base, size, value)


class Uart:
    """What a kernel prints through: an Arm SBSA UART, whose FIFO is always empty."""

    DATA, FLAGS, MASK, RAW, MASKED, CLEAR = 0x0, 0x18, 0x38, 0x3C, 0x40, 0x44
    # The flags of empty FIFOs, and the bit of the transmit interrupt.
    EMPTY, TRANSMIT = 0x90, 1 << 5

    def __init__(self) -> None:
        self.core: Core | None = None
        self.line = bytearray()
        self.mask = self.raw = 0

    def _signal(self) -> None:
        if self.core is not None:
            self.core.signal(UART_IRQ, bool(self.raw & self.mask))

    def flush(self) -> None:
        """Print a line that has not ended, such as a prompt."""
        if self.line:
            print(self.line.decode(errors="replace").rstrip("\r"), flush=True)
            self.line.clear()

    def read(self, offset: int, size: int) -> int:
        return {
            self.FLAGS: self.EMPTY,
            self.MASK: self.mask,
            self.MASKED: self.raw & self.mask,
            self.RAW: self.raw,
        }.get(offset, 0)

    def write(self, offset: int, size: int, value: int) -> None:
        if offset == self.DATA:
            if value & 0xFF == ord("\n"):
                self.line = self.line or bytearray(b"\r")
                self.flush()
            else:
                self.line.append(value & 0xFF)
            self.raw |= self.TRANSMIT
        elif offset == self.MASK:
            self.mask = value
        elif offset == self.CLEAR:
            self.raw &= ~value
        self._signal()


def describe() -> str:
    return "\n".join(f"  {name:<8} {text}" for name, text in OPTIONS.items())


def device_tree(append: str, initrd: int) -> bytes:
    """What tells the kernel of this board, with an initial RAM disk of `initrd` bytes."""
    cells, text = fdt.cells, fdt.text
    level = 4
    timer = [cell for n in (13, 14, 11, 10) for cell in (1, n, level)]
    return fdt.build(
        {
            "#address-cells": cells(2),
            "#size-cells": cells(2),
            "chosen": {
                "bootargs": text(append),
                "linux,initrd-end": cells(0, INITRD + initrd),
                "linux,initrd-start": cells(0, INITRD),
                "stdout-path": text("/uart"),
            },
            "compatible": text("linux,dummy-virt"),
            "cpus": {
                "#address-cells": cells(1),
                "#size-cells": cells(0),
                "cpu@0": {
                    "compatible": text("arm,cortex-a57"),
                    "device_type": text("cpu"),
                    "reg": cells(0),
                },
            },
            "gic": {
                "#interrupt-cells": cells(3),
                "compatible": text("arm,gic-400"),
                "interrupt-controller": b"",
                "phandle": cells(1),
                "reg": cells(0, DISTRIBUTOR, 0, 0x1000, 0, CPU_INTERFACE, 0, 0x2000),
            },
            "interrupt-parent": cells(1),
            "memory": {"device_type": text("memory"), "reg": cells(0, RAM, 0, RAM_SIZE)},
            "psci": {"compatible": text("arm,psci-1.0"), "method": text("smc")},
            "timer": {
                "clock-frequency": cells(RATE),
                "compatible": text("arm,armv8-timer"),
                "interrupts": cells(*timer),
            },
            "uart": {
                "compatible": text("arm,sbsa-uart"),
                "current-speed": cells(115200),
                "interrupts": cells(0, UART_SPI, level),
                "reg": cells(0, UART, 0, UART_SIZE),
            },
        }
    )


def firmware_call(cpu: Cpu) -> bool:
    """Answer the PSCI call that an SMC made; False for one that ends the run."""
    call = cpu.read("x0") & 0xFFFFFFFF
    if call in (SYSTEM_OFF, SYSTEM_RESET):
        print("the kernel turned the board off" if call == SYSTEM_OFF else "the kernel reset")
        return False
    cpu.write("x0", PSCI_1_0 if call == PSCI_VERSION else NOT_SUPPORTED)
    return True


def run(emulator: Emulator, options: Mapping[str, Sequence[str]]) -> None:
    if unknown := sorted(options.keys() - OPTIONS.keys()):
        raise SystemExit(f"{', '.join(unknown)}: this machine takes {', '.join(OPTIONS)}")
    if "kernel" not in options:
        raise SystemExit("name a kernel: kernel=PATH")
    path = Path(options["kernel"][-1])
    try:
        image = unpacked(path.read_bytes())
    except (struct.error, zlib.error) as e:
        raise SystemExit(f"{path}: {e}") from None
    try:
        deadline = emulator.deadline(float(options.get("budget", ["60"])[-1]))
    except ValueError as e:
        raise SystemExit(f"an option is wrong: {e}") from None
    if not 0 < image_size(image) <= TREE - RAM:
        raise SystemExit("the kernel is no arm64 Image that fits")
    initrd = Path(options["initrd"][-1]).read_bytes() if "initrd" in options else b""
    append = " ".join(options.get("append", ["earlycon"]))
    tree = device_tree(append, len(initrd))

    board = Board()
    cpu = emulator.cpu("arm64", features=["el1"], model="cortex-a57")
    cpu.map_ram(RAM, RAM_SIZE)
    cpu.map_registers(board)
    for at, data in ((RAM, image), (INITRD, initrd), (TREE, tree)):
        cpu.mem_write(at, data)
    cpu.write("x0", TREE)
    kernel = cpu.kernel64(TREE, RAM, attach=board.attach, wire=board.wire)
    ended = False

    def on_exception(trap: Trap) -> None:
        nonlocal ended
        if firmware_call(cpu) if trap.smc else kernel.deliver(trap):
            return
        if not trap.smc:
            print(f"exception {trap} at {cpu.read('pc'):#x}, which nothing takes")
        ended = True
        cpu.stop()

    cpu.on_exception(on_exception)
    cpu.map_missing("the kernel", lambda: True)
    outcome = None
    while not ended and not deadline.over() and (outcome is None or outcome.stopped):
        step, started = deadline.slice(kernel.slice), time.monotonic()
        begin = RAM if outcome is None else cpu.read("pc")
        outcome = cpu.run(begin, at_block=True, exits=kernel.exits, seconds=step)
        if not ended and not kernel.resume(idle=time.monotonic() - started < step):
            break
    kernel.detach()
    print(outcome)
    cpu.report()


def unpacked(kernel: bytes) -> bytes:
    """The Image in `kernel`: a bare one, one in gzip, or gzip in the kernel's EFI wrapper."""
    if kernel[4:8] == b"zimg":
        at, size = struct.unpack_from("<II", kernel, 8)
        kernel = kernel[at : at + size]
    return zlib.decompress(kernel, zlib.MAX_WBITS | 16) if kernel[:2] == b"\x1f\x8b" else kernel
