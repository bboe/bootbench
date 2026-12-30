"""The part of Capstone that bootbench uses, since it ships no annotations."""

from collections.abc import Iterator

from capstone.arm64 import Arm64Op

CS_ARCH_ARM64: int
CS_MODE_ARM: int

class CsInsn:
    mnemonic: str
    operands: list[Arm64Op]

    def reg_name(self, reg_id: int, default: str | None = None) -> str: ...

class Cs:
    detail: bool

    def __init__(self, arch: int, mode: int) -> None: ...
    def disasm(self, code: bytes, offset: int, count: int = 0) -> Iterator[CsInsn]: ...
