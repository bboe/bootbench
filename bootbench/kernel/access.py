"""What address an AArch64 load or store reached for, worked out from the instruction."""

import functools
import re

import capstone
import unicorn
import unicorn.arm64_const as A
from capstone.arm64 import (
    ARM64_EXT_SXTW,
    ARM64_EXT_UXTW,
    ARM64_OP_IMM,
    ARM64_OP_MEM,
    ARM64_OP_REG,
    Arm64Op,
)

MASK32, MASK64 = (1 << 32) - 1, (1 << 64) - 1
# A load or store with EL0's rights, such as `ldtr`: the bits that say so, their
# values, and the one that differs from the plain form with the same address.
UNPRIVILEGED_MASK, UNPRIVILEGED, AS_EL0 = 0x3F200C00, 0x38000800, 0x800
# The stores, and the atomics that load what they replace: those need write access too.
WRITES = re.compile("st|cas|swp|ld(add|clr|eor|set|smax|smin|umax|umin)")


@functools.cache
def _disassembler() -> capstone.Cs:
    disassembler = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_ARM)
    disassembler.detail = True
    return disassembler


def _index(uc: unicorn.Uc, instruction: capstone.CsInsn, operand: Arm64Op) -> int:
    """What a load's or store's index register adds to its base: extended, then shifted."""
    value = _register(uc, instruction, operand.mem.index)
    if operand.ext in (ARM64_EXT_SXTW, ARM64_EXT_UXTW):
        value &= MASK32
    if operand.ext == ARM64_EXT_SXTW and value >> 31:
        value -= 1 << 32
    return value << operand.shift.value


def _register(uc: unicorn.Uc, instruction: capstone.CsInsn, register: int) -> int:
    name = instruction.reg_name(register).upper().replace("W", "X")
    value: int = uc.reg_read(getattr(A, "UC_ARM64_REG_" + name))
    return value


def accessed(uc: unicorn.Uc, word: int, pc: int) -> tuple[int, bool]:
    """The address the instruction `word` at `pc` reached for, and whether it writes."""
    if word & UNPRIVILEGED_MASK == UNPRIVILEGED:
        word &= ~AS_EL0  # capstone 5.0.6 decodes no `ldtr`
    instruction = next(_disassembler().disasm(word.to_bytes(4, "little"), pc))
    operands = {op.type: op for op in reversed(instruction.operands)}
    if instruction.mnemonic == "dc":
        # `dc zva, xN`, which a C library zeroes memory with, aborts as a
        # store to the address in xN.
        return _register(uc, instruction, operands[ARM64_OP_REG].reg), True
    if (operand := operands.get(ARM64_OP_MEM)) is None:
        # A load of a literal, which capstone gives as the address it reads.
        return operands[ARM64_OP_IMM].imm & MASK64, False
    address = _register(uc, instruction, operand.mem.base) + operand.mem.disp
    if operand.mem.index:
        address += _index(uc, instruction, operand)
    return address & MASK64, WRITES.match(instruction.mnemonic) is not None
