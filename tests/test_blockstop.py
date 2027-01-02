import pytest
import unicorn
import unicorn.arm_const as A
from programs import make_cpu

from bootbench import blockstop

# add r0, r0, #1; ldr r2, [r1]; b <the add>
LOOP = (0xE2800001, 0xE5912000, 0xEAFFFFFC)


@pytest.fixture(params=["exact", "native", "python"])
def looping(request, monkeypatch):
    """A CPU whose loop asks for a stop at each tenth load, and that stop."""
    if request.param != "exact":
        monkeypatch.setattr(blockstop, "exact", lambda: False)
    elif not blockstop.exact():
        pytest.skip("this Unicorn's own stop is not exact")
    if request.param == "python":
        monkeypatch.setattr(blockstop, "works", lambda: False)
    uc = make_cpu(*LOOP)
    uc.reg_write(A.UC_ARM_REG_R1, 0x1800)
    stop = blockstop.BlockStop(uc)
    loads = []

    def on_load(*_):
        loads.append(1)
        if len(loads) % 10 == 0:
            stop.request()

    uc.hook_add(unicorn.UC_HOOK_MEM_READ, on_load)
    return uc, stop


def test_a_cleared_stop_lets_the_next_run_go_on(looping):
    uc, stop = looping
    uc.emu_start(0x1000, 0xFFFFFFFF)
    first = uc.reg_read(A.UC_ARM_REG_R0)
    assert stop.asked_for
    stop.clear()
    assert not stop.asked_for
    uc.emu_start(0x1000, 0xFFFFFFFF)
    assert uc.reg_read(A.UC_ARM_REG_R0) >= first + 9


def test_a_stop_lands_where_a_block_starts(looping):
    uc, _ = looping
    uc.emu_start(0x1000, 0xFFFFFFFF)
    assert uc.reg_read(A.UC_ARM_REG_PC) == 0x1000
    assert uc.reg_read(A.UC_ARM_REG_R0) in (10, 11)


def test_the_native_stop_works_on_this_unicorn():
    assert blockstop.works()
