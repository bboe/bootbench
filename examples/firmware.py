"""A first look at firmware for a board that you know little about.

    bootbench run --machine examples/firmware.py image=fw.bin at=80000000

Every address outside the memory you give it is a register that reads as what was last
written there. The report lists the registers that the firmware read most. When the run hangs,
the first of them is most often a status bit that the code waits for: set it with `answer`.
"""

import collections
from collections.abc import Mapping, Sequence
from pathlib import Path

from bootbench.emulator import Emulator

OPTIONS = {
    "answer": "ADDR=VALUE: what a register reads, hex. Can be given again",
    "arch": "arm, unless given, or arm64",
    "at": "where the image goes, hex. The run starts there, unless `entry` is given",
    "entry": "where to start, hex",
    "image": "the firmware",
    "ram": "the size of the memory, hex: 1000000, unless given. It starts at `at`",
    "registers": "START-END: where the registers are, hex: 10000000-1fffffff, unless given",
    "seconds": "how long to run for: 5, unless given",
    "uart": "where the firmware writes the characters it prints, hex",
}


class Unknown:
    """A window of registers that nobody has modeled yet."""

    def __init__(self, start: int, end: int, uart: int, answers: Mapping[int, int]) -> None:
        self.start, self.size, self.uart = start, end + 1 - start, uart
        self.values = {address - start: value for address, value in answers.items()}
        self.fixed = set(self.values)
        self.reads: collections.Counter[int] = collections.Counter()

    def read(self, offset: int, size: int) -> int:
        self.reads[self.start + offset] += 1
        return self.values.get(offset, 0)

    def write(self, offset: int, size: int, value: int) -> None:
        if self.start + offset == self.uart:
            print(chr(value & 0xFF), end="")
        elif offset not in self.fixed:
            self.values[offset] = value


def describe() -> str:
    return "\n".join(f"  {name:<10} {text}" for name, text in OPTIONS.items())


def numbers(text: str, between: str) -> tuple[int, int]:
    """The two hex numbers of `text`, with `between` between them."""
    first, _, second = text.partition(between)
    return int(first, 16), int(second, 16)


def run(emulator: Emulator, options: Mapping[str, Sequence[str]]) -> None:
    if unknown := sorted(options.keys() - OPTIONS.keys()):
        raise SystemExit(f"no option {', '.join(unknown)}")
    given = {name: values[-1] for name, values in options.items()}
    if missing := sorted({"at", "image"} - given.keys()):
        raise SystemExit(f"this machine needs {' and '.join(missing)}")
    image, entry = Path(given["image"]).read_bytes(), given.get("entry", given["at"])
    try:
        at, begin, seconds = int(given["at"], 16), int(entry, 16), float(given.get("seconds", "5"))
        start, end = numbers(given.get("registers", "10000000-1fffffff"), "-")
        answers = dict(numbers(word, "=") for word in options.get("answer", ()))
        registers = Unknown(start, end, int(given.get("uart", "-1"), 16), answers)
        cpu = emulator.cpu(given.get("arch", "arm"))
        ram = int(given.get("ram", "1000000"), 16)
        cpu.map_ram(at, ram)
        cpu.map_registers(registers)
        if len(image) > ram:
            raise ValueError(f"{len(image):#x} bytes do not fit in {ram:#x} of memory")
        cpu.mem_write(at, image)
        cpu.report_unmapped()
        print(cpu.run(begin, code=[(at, len(image))], seconds=seconds))
    except ValueError as e:
        raise SystemExit(f"an option is wrong: {e}") from None
    print(f"pc={cpu.read('pc'):#x}")
    for address, count in registers.reads.most_common(8):
        print(f"register {address:#x} was read {count} times")
    cpu.report()
