"""The smallest board: a CPU, some memory and a serial port, and a program that prints.

bootbench run --machine examples/hello.py
"""

import struct
from collections.abc import Mapping, Sequence

from bootbench.emulator import Emulator

RAM, UART = 0x80000000, 0x10000000

MESSAGE = b"hello from an emulated board\n\0"
PROGRAM = (
    0xE3A00201,  # mov r0, #0x10000000: the serial port
    0xE28F1010,  # adr r1, message
    0xE4D12001,  # next: ldrb r2, [r1], #1
    0xE3520000,  # cmp r2, #0
    0x15802000,  # strne r2, [r0]
    0x1AFFFFFB,  # bne next
    0xEAFFFFFE,  # b .
)


class Uart:
    """A serial port with one register: a character written there is sent."""

    start, size = UART, 0x1000

    def read(self, offset: int, size: int) -> int:
        return 0

    def write(self, offset: int, size: int, value: int) -> None:
        print(chr(value), end="")


def run(emulator: Emulator, options: Mapping[str, Sequence[str]]) -> None:
    cpu = emulator.cpu("arm", model="cortex-a7")
    cpu.map_ram(RAM, 0x100000)
    cpu.map_registers(Uart())
    image = struct.pack(f"<{len(PROGRAM)}I", *PROGRAM) + MESSAGE
    cpu.mem_write(RAM, image)
    # `code` says where to look for `b .`, at which the run ends.
    print(cpu.run(RAM, code=[(RAM, len(image))], seconds=5))
    cpu.report()
