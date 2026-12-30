"""AArch64 system registers and exception state, for a 64-bit CPU.

Unicorn's raw access names a system register `(crn, crm, op0, op1, op2)`. A read
takes that name, and a write takes it with the value after it.
"""

import unicorn.arm64_const as A

SYSREG = A.UC_ARM64_REG_CP_REG

SCTLR_EL1, TCR_EL1 = (1, 0, 3, 0, 0), (2, 0, 3, 0, 2)

# PSTATE: EL1h with D, A, I and F masked, as an exception enters.
EL1H_MASKED = 0x3C5
# Where a lower EL that runs AArch32 enters the vector table.
LOWER_AARCH32 = 0x600
