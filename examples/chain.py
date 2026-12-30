"""A boot chain on two CPUs: a 32-bit boot ROM loads 64-bit firmware and starts it.

    bootbench run --machine examples/chain.py

Many parts boot so. The ROM copies an image from flash into memory, writes its address to the
reset controller, and resets the core into 64-bit code. Here each CPU is one of Unicorn's, and
the two share the memory, so the firmware finds what the ROM left.
"""

import struct
from collections.abc import Callable, Mapping, Sequence

from bootbench.emulator import Emulator

ROM, FLASH, RESET, UART, RAM = 0x0, 0x08000000, 0x10000000, 0x10001000, 0x40000000

# What it loads, in 64-bit code.
FIRMWARE = (
    0xD2A20000,  # mov x0, #0x10000000
    0x91400400,  # add x0, x0, #0x1000: the serial port
    0x528006C1,  # mov w1, #'6'
    0xB9000001,  # str w1, [x0]
    0x52800681,  # mov w1, #'4'
    0xB9000001,  # str w1, [x0]
    0x52800141,  # mov w1, #'\n'
    0xB9000001,  # str w1, [x0]
    0x14000000,  # b .
)
# The ROM, in 32-bit code.
LOADER = (
    0xE3A00302,  # mov r0, #0x08000000: the flash
    0xE3A01101,  # mov r1, #0x40000000: memory
    0xE3A02040,  # mov r2, #64: how much to copy
    0xE4903004,  # next: ldr r3, [r0], #4
    0xE4813004,  # str r3, [r1], #4
    0xE2522004,  # subs r2, r2, #4
    0x1AFFFFFB,  # bne next
    0xE3A00201,  # mov r0, #0x10000000: the reset controller
    0xE3A01101,  # mov r1, #0x40000000
    0xE5801000,  # str r1, [r0]
    0xEAFFFFFE,  # b .: until the reset comes
)


class Registers:
    """The reset controller, which calls `reset` with the address it is given, and the UART."""

    start, size = RESET, 0x2000

    def __init__(self, reset: Callable[[int], None]) -> None:
        self.reset = reset

    def read(self, offset: int, size: int) -> int:
        return 0

    def write(self, offset: int, size: int, value: int) -> None:
        if offset == RESET - self.start:
            self.reset(value)
        elif offset == UART - self.start:
            print(chr(value), end="")


def run(emulator: Emulator, options: Mapping[str, Sequence[str]]) -> None:
    vectors: list[int] = []
    rom = emulator.cpu("arm", model="cortex-a7")

    def reset(address: int) -> None:
        vectors.append(address)
        rom.stop()

    registers = Registers(reset)
    rom.map_rom(ROM, words(LOADER))
    rom.map_rom(FLASH, words(FIRMWARE))
    rom.map_ram(RAM, 0x100000)
    rom.map_registers(registers)
    outcome = rom.run(ROM, seconds=5)
    if not vectors:
        raise SystemExit(f"the ROM started nothing: {outcome}")
    print(f"the ROM reset the core into 64-bit code at {vectors[0]:#x}")

    core = emulator.cpu("arm64")
    core.map_ram(RAM, 0x100000, below=rom)
    core.map_registers(registers)
    print(core.run(vectors[0], code=[(RAM, 4 * len(FIRMWARE))], seconds=5))
    for cpu in (rom, core):
        cpu.report()


def words(code: Sequence[int]) -> bytes:
    return struct.pack(f"<{len(code)}I", *code)
