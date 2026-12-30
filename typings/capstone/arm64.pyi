ARM64_EXT_SXTW: int
ARM64_EXT_UXTW: int
ARM64_OP_IMM: int
ARM64_OP_MEM: int
ARM64_OP_REG: int

class Arm64OpMem:
    base: int
    disp: int
    index: int

class Shift:
    value: int

class Arm64Op:
    ext: int
    imm: int
    mem: Arm64OpMem
    reg: int
    shift: Shift
    type: int
