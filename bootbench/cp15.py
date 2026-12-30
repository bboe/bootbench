"""CP15 registers, as Unicorn's raw access names them for a 32-bit CPU.

A read takes a register's name, and a write takes it with the value after it.
"""

import unicorn.arm_const as A

CP15 = A.UC_ARM_REG_CP_REG

type Cp15 = tuple[int, int, int, int, int, int, int]


def _name(crn: int, crm: int, opc1: int, opc2: int) -> Cp15:
    """The register in the bank the kernel uses."""
    return (15, 0, 0, crn, crm, opc1, opc2)


SCTLR, TTBR0 = _name(1, 0, 0, 0), _name(2, 0, 0, 0)
