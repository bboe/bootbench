import pytest
import unicorn.arm64_const as A
from kernel_machine import make_cpu64

from bootbench.kernel.access import accessed


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        (0xF9000020, (0x1000, True)),  # str x0, [x1]
        (0xA9000820, (0x1000, True)),  # stp x0, x2, [x1]
        (0xF9400020, (0x1000, False)),  # ldr x0, [x1]
        (0xF8627820, (0x1080, False)),  # ldr x0, [x1, x2, lsl #3]
        (0x3823C820, (0xFFF, True)),  # strb w0, [x1, w3, sxtw]
        (0xB8635820, (0x1000 + (0xFFFFFFFF << 2), False)),  # ldr w0, [x1, w3, uxtw #2]
        (0xF94007E0, (0x2008, False)),  # ldr x0, [sp, #8]
        (0xF8408820, (0x1008, False)),  # ldtr x0, [x1, #8]
        (0xF81F8820, (0xFF8, True)),  # sttr x0, [x1, #-8]
        (0xD50B7421, (0x1000, True)),  # dc zva, x1
        (0xF8220020, (0x1000, True)),  # ldadd x2, x0, [x1]
        (0xF8228020, (0x1000, True)),  # swp x2, x0, [x1]
        (0xC8A27C20, (0x1000, True)),  # cas x2, x0, [x1]
        (0xF8BFC020, (0x1000, False)),  # ldapr x0, [x1]
        (0x5C0075A5, (0x7FA9E40EB4, False)),  # ldr d5, #+0xeb4
    ],
)
def test_accessed_gives_the_address_and_the_direction(word, expected):
    uc = make_cpu64().uc
    uc.reg_write(A.UC_ARM64_REG_X1, 0x1000)
    uc.reg_write(A.UC_ARM64_REG_X2, 0x10)
    uc.reg_write(A.UC_ARM64_REG_X3, 0x5FFFFFFFF)  # w3 is -1
    uc.reg_write(A.UC_ARM64_REG_SP, 0x2000)
    assert accessed(uc, word, 0x7FA9E40000) == expected
