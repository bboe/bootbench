import gc
import threading

import pytest
import unicorn
import unicorn.arm_const as A
from programs import make_cpu

from bootbench import emu

# mov r0, #1; add r0, r0, #1; b <the add>
LOOP = (0xE3A00001, 0xE2800001, 0xEAFFFFFD)


@pytest.fixture(autouse=True)
def uninterrupted(monkeypatch):
    monkeypatch.setattr(emu, "INTERRUPTED", threading.Event())


def test_run_collects_no_garbage_until_it_ends():
    uc, collects = make_cpu(*LOOP), []
    uc.hook_add(
        unicorn.UC_HOOK_CODE, lambda *_: collects.append(gc.isenabled()), begin=0x1000, end=0x1000
    )
    emu.run(uc, 0x1000, 0x1008, 5, 0)
    assert collects == [False]
    assert gc.isenabled()


def test_run_ends_at_its_instruction_budget():
    uc = make_cpu(*LOOP)
    outcome = emu.run(uc, 0x1000, emu.NOWHERE, 0, 5)
    assert (outcome.end, str(outcome)) == (emu.End.STOPPED, "stopped after count")
    assert uc.reg_read(A.UC_ARM_REG_R0) == 3


def test_run_ends_at_its_time_budget():
    outcome = emu.run(make_cpu(*LOOP), 0x1000, emu.NOWHERE, 0.05, 0)
    # A busy computer can stop it late.
    assert outcome.end is emu.End.STOPPED
    assert str(outcome).startswith("stopped after ")


def test_run_ends_at_until():
    outcome = emu.run(make_cpu(*LOOP), 0x1000, 0x1008, 5, 0)
    assert (outcome.end, str(outcome)) == (emu.End.REACHED, "reached 0x1008")


def test_run_ends_when_interrupted_and_none_starts_after(monkeypatch):
    uc = make_cpu(*LOOP)
    uc.hook_add(
        unicorn.UC_HOOK_CODE, lambda *_: emu.interrupt(None, None), begin=0x1008, end=0x1008
    )
    outcome = emu.run(uc, 0x1000, emu.NOWHERE, 5, 0)
    assert (outcome.end, str(outcome)) == (emu.End.INTERRUPTED, "interrupted")
    uc.reg_write(A.UC_ARM_REG_R0, 0)
    outcome = emu.run(uc, 0x1000, emu.NOWHERE, 5, 0)
    assert (outcome.end, str(outcome)) == (emu.End.INTERRUPTED, "interrupted")
    assert uc.reg_read(A.UC_ARM_REG_R0) == 0


def test_run_raises_unicorns_error_and_forgets_the_run():
    uc = make_cpu(0xE5910000)  # ldr r0, [r1]
    with pytest.raises(unicorn.UcError):
        emu.run(uc, 0x1000, emu.NOWHERE, 5, 0)
    assert emu.CURRENT == []
    assert gc.isenabled()
