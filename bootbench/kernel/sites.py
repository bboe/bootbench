"""The virtual timer's registers, as a kernel's instructions name them."""

from .timer import TimerRegister

# The virtual timer's registers as an MRS or MSR hook names them, (op0, op1,
# crn, crm, op2).
TIMER_REGS: dict[tuple[int, int, int, int, int], TimerRegister] = {
    (3, 3, 14, 3, 1): "ctl",
    (3, 3, 14, 3, 0): "tval",
    (3, 3, 14, 3, 2): "cval",
    (3, 3, 14, 0, 2): "count",
}
