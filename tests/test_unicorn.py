import importlib.metadata
import platform
import subprocess
import sys

import pytest

from bootbench import blockstop

# A 32-bit `vshl.u64 d2, d4, d17`, which QEMU expands with a negation of one
# 64-bit lane. Unicorn 2.1.4's arm64 backend encodes that as an unallocated
# vector instruction and the host dies of SIGILL; `vendor/unicorn` patches it.
# It runs in a process of its own, so that signal does not end the tests.
PROGRAM = """
import struct, unicorn
from unicorn import arm_const as A
uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
uc.mem_map(0, 0x1000)
code = (0xE3A0160F, 0xEE011F50, 0xE3A00101, 0xEEE80A10, 0xF3312484)
uc.mem_write(0, struct.pack("<5I", *code))
uc.reg_write(A.UC_ARM_REG_D4, 0x8000000000000001)
uc.reg_write(A.UC_ARM_REG_D17, 0xFF)
uc.emu_start(0, 4 * len(code))
print(hex(uc.reg_read(A.UC_ARM_REG_D2)))
"""


def patched():
    """Whether the Unicorn installed is the one that `vendor/unicorn` builds."""
    origin = importlib.metadata.distribution("unicorn").read_text("direct_url.json")
    return "vendor/unicorn" in (origin or "")


@pytest.mark.skipif(
    platform.machine() in ("aarch64", "arm64") and not patched(),
    reason="on an arm64 host this needs the Unicorn in vendor/unicorn",
)
def test_a_neon_shift_of_one_64_bit_lane_runs():
    done = subprocess.run(
        [sys.executable, "-c", PROGRAM], capture_output=True, check=False, text=True
    )
    assert done.returncode == 0, done.stderr
    # A shift by -1, a right shift of the unsigned lane.
    assert done.stdout.strip() == "0x4000000000000000"


@pytest.mark.skipif(not patched(), reason="this needs the Unicorn in vendor/unicorn")
def test_a_stop_from_another_thread_is_exact():
    assert blockstop.exact()
