"""What a kernel needs of an ARM core to keep running.

A kernel sleeps in `wfi` until its timer interrupt arrives. Unicorn has no
interrupt controller, and it drops writes to the generic timer's control
register, so both are modeled here: the virtual timer, and a GICv2. Unicorn also
takes no exception itself, so each is entered here into the kernel's vectors.
"""
