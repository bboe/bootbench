"""AArch64 system registers and exception state, for a 64-bit CPU.

Unicorn's raw access names a system register `(crn, crm, op0, op1, op2)`. A read
takes that name, and a write takes it with the value after it.
"""

import unicorn.arm64_const as A

SYSREG = A.UC_ARM64_REG_CP_REG

CNTFRQ_EL0, CNTVCT_EL0 = (14, 0, 3, 3, 0), (14, 0, 3, 3, 2)
SCTLR_EL1, SPSR_EL1 = (1, 0, 3, 0, 0), (4, 0, 3, 0, 0)
TCR_EL1, VBAR_EL1 = (2, 0, 3, 0, 2), (12, 0, 3, 0, 0)

# PSTATE: the I bit, and EL1h and EL1t with D, A, I and F masked, as an exception
# enters.
PSTATE_I, EL1H_MASKED, EL1T_MASKED = 0x80, 0x3C5, 0x3C4
# Where a lower EL that runs AArch32 enters the vector table.
LOWER_AARCH32 = 0x600
