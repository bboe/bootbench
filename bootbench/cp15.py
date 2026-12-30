"""CP15 registers, as Unicorn's raw access names them for a 32-bit CPU.

A read takes a register's name, and a write takes it with the value after it.
"""

import unicorn.arm_const as A

CP15 = A.UC_ARM_REG_CP_REG

type Cp15 = tuple[int, int, int, int, int, int, int]


def _name(crn: int, crm: int, opc1: int, opc2: int, is64: int = 0) -> Cp15:
    """The register in the bank the kernel uses."""
    return (15, is64, 0, crn, crm, opc1, opc2)


CNTFRQ, CNTVCT = _name(14, 0, 0, 0), _name(0, 14, 1, 0, 1)
SCTLR, VBAR, DACR = _name(1, 0, 0, 0), _name(12, 0, 0, 0), _name(3, 0, 0, 0)
TTBR0, TTBCR = _name(2, 0, 0, 0), _name(2, 0, 0, 2)
DFSR, IFSR, DFAR, IFAR = (
    _name(5, 0, 0, 0),
    _name(5, 0, 0, 1),
    _name(6, 0, 0, 0),
    _name(6, 0, 0, 2),
)
# SCTLR: the MMU, high vectors, big-endian exceptions and Thumb exceptions.
SCTLR_M, SCTLR_V, SCTLR_EE, SCTLR_TE = 1, 1 << 13, 1 << 25, 1 << 30
# TTBCR's EAE bit: the long-descriptor format.
TTBCR_EAE = 1 << 31
