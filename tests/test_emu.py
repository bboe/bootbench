import gc
import struct
import threading

import pytest
import unicorn
import unicorn.arm64_const as A64
import unicorn.arm_const as A
from programs import make_cpu, words

from bootbench import emu

CODE = [(0x1000, 0x100)]
# mov r0, #1; add r0, r0, #1; b <the add>
LOOP = (0xE3A00001, 0xE2800001, 0xEAFFFFFD)


@pytest.fixture(autouse=True)
def uninterrupted(monkeypatch):
    monkeypatch.setattr(emu, "INTERRUPTED", threading.Event())


@pytest.mark.parametrize("seconds", [-1, float("inf"), float("nan")])
def test_a_budget_that_is_no_length_of_time_is_refused(seconds):
    with pytest.raises(ValueError, match="seconds"):
        emu.Deadline(seconds)


def test_deadline_counts_down(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(emu.time, "monotonic", lambda: now[0])
    deadline = emu.Deadline(5)
    now[0] = 103
    assert deadline.left() == 2
    assert (deadline.slice(1), deadline.slice(9)) == (1, 2)
    assert not deadline.over()
    now[0] = 106
    assert deadline.over()
    assert deadline.left() > 0  # a timeout of 0 would be none


def test_deadline_of_zero_never_ends():
    deadline = emu.Deadline(0)
    assert not deadline.over()
    assert (deadline.left(), deadline.slice(1)) == (0, 1)


def test_run_asks_again_for_a_stop_that_was_missed():
    uc, asked = make_cpu(*LOOP), []

    def stop():
        asked.append(1)
        if len(asked) == 3:
            uc.emu_stop()

    assert emu.run(uc, 0x1000, emu.NOWHERE, 0.01, 0, CODE, stop).stopped
    assert len(asked) >= 3


def test_run_collects_no_garbage_until_it_ends():
    uc, collects = make_cpu(*LOOP), []
    uc.hook_add(
        unicorn.UC_HOOK_CODE, lambda *_: collects.append(gc.isenabled()), begin=0x1000, end=0x1000
    )
    emu.run(uc, 0x1000, 0x1008, 5, 0, CODE)
    assert collects == [False]
    assert gc.isenabled()


def test_run_ends_at_a_park():
    uc = make_cpu(0xE3A00001, 0xEAFFFFFE)  # mov r0, #1; b .
    outcome = emu.run(uc, 0x1000, emu.NOWHERE, 5, 0, CODE)
    assert (outcome.end, str(outcome)) == (emu.End.PARKED, "parked at 0x1004: a branch to itself")


def test_run_ends_at_a_stop_inside_code_that_ran_before():
    uc = make_cpu(*LOOP)
    emu.run(uc, 0x1000, emu.NOWHERE, 0, 30, CODE)
    emu.run(uc, 0x1000, emu.NOWHERE, 0.05, 0, CODE)
    assert emu.run(uc, 0x1000, 0x1008, 5, 0, CODE).reached
    outcome = emu.run(uc, 0x1000, emu.NOWHERE, 5, 0, CODE, exits=[0x1008])
    assert (outcome.stopped, outcome.pc) == (True, 0x1008)


def test_run_ends_at_a_thumb_park():
    uc = make_cpu(0xE7FE2001)  # movs r0, #1; b .
    outcome = emu.run(uc, 0x1001, emu.NOWHERE, 5, 0, CODE)
    assert (outcome.end, str(outcome)) == (emu.End.PARKED, "parked at 0x1002: a branch to itself")


def test_run_ends_at_an_arm64_park():
    uc = unicorn.Uc(unicorn.UC_ARCH_ARM64, unicorn.UC_MODE_ARM)
    uc.mem_map(0x1000, 0x1000)
    uc.mem_write(0x1000, struct.pack("<2I", 0xD2800020, 0x14000000))  # mov x0, #1; b .
    outcome = emu.run(uc, 0x1000, emu.NOWHERE, 5, 0, CODE)
    assert (outcome.end, str(outcome)) == (emu.End.PARKED, "parked at 0x1004: a branch to itself")
    assert uc.reg_read(A64.UC_ARM64_REG_X0) == 1


def test_run_ends_at_an_extra_exit():
    uc = make_cpu(*LOOP)
    outcome = emu.run(uc, 0x1000, emu.NOWHERE, 5, 0, CODE, exits=[0x1004])
    assert (outcome.end, outcome.pc) == (emu.End.STOPPED, 0x1004)
    assert str(outcome).endswith("by a hook or at a wfi nothing wakes")
    assert uc.reg_read(A.UC_ARM_REG_PC) == 0x1004


def test_run_ends_at_bytes_that_park_in_the_other_instruction_set():
    # mov r0, #1; add lr, r0, #0x3f80000, whose low half reads as a Thumb `b .`
    uc = make_cpu(0xE3A00001, 0xE280E7FE)
    outcome = emu.run(uc, 0x1000, emu.NOWHERE, 5, 0, CODE)
    assert outcome.end is emu.End.MISREAD
    assert (
        str(outcome)
        == "stopped at 0x1004, whose bytes read as a branch to itself in the other mode"
    )


def test_run_ends_at_its_instruction_budget():
    uc = make_cpu(*LOOP)
    outcome = emu.run(uc, 0x1000, emu.NOWHERE, 0, 5, CODE)
    assert (outcome.end, str(outcome)) == (emu.End.STOPPED, "stopped after count")
    assert uc.reg_read(A.UC_ARM_REG_R0) == 3


def test_run_ends_at_its_time_budget():
    outcome = emu.run(make_cpu(*LOOP), 0x1000, emu.NOWHERE, 0.05, 0, CODE)
    # A busy computer can stop it late.
    assert outcome.end is emu.End.STOPPED
    assert str(outcome).startswith("stopped after ")


def test_run_ends_at_until():
    outcome = emu.run(make_cpu(*LOOP), 0x1000, 0x1008, 5, 0, CODE)
    assert (outcome.end, str(outcome)) == (emu.End.REACHED, "reached 0x1008")


def test_run_ends_when_interrupted_and_none_starts_after(monkeypatch):
    uc = make_cpu(*LOOP)
    uc.hook_add(
        unicorn.UC_HOOK_CODE, lambda *_: emu.interrupt(None, None), begin=0x1008, end=0x1008
    )
    outcome = emu.run(uc, 0x1000, emu.NOWHERE, 5, 0, CODE)
    assert (outcome.end, str(outcome)) == (emu.End.INTERRUPTED, "interrupted")
    uc.reg_write(A.UC_ARM_REG_R0, 0)
    outcome = emu.run(uc, 0x1000, emu.NOWHERE, 5, 0, CODE)
    assert (outcome.end, str(outcome)) == (emu.End.INTERRUPTED, "interrupted")
    assert uc.reg_read(A.UC_ARM_REG_R0) == 0


def test_run_goes_on_where_a_hook_takes_a_park_over():
    # mov r0, #1; b .; mov r0, #2; b .
    uc = make_cpu(0xE3A00001, 0xEAFFFFFE, 0xE3A00002, 0xEAFFFFFE)
    uc.hook_add(
        unicorn.UC_HOOK_CODE,
        lambda uc, *_: uc.reg_write(A.UC_ARM_REG_PC, 0x1008),
        begin=0x1004,
        end=0x1004,
    )
    outcome = emu.run(uc, 0x1000, emu.NOWHERE, 5, 0, CODE, taken=0x1004)
    assert (outcome.end, outcome.pc) == (emu.End.PARKED, 0x100C)
    assert uc.reg_read(A.UC_ARM_REG_R0) == 2


def test_run_raises_unicorns_error_and_forgets_the_run():
    uc = make_cpu(0xE5910000)  # ldr r0, [r1]
    with pytest.raises(unicorn.UcError):
        emu.run(uc, 0x1000, emu.NOWHERE, 5, 0, CODE)
    assert emu.CURRENT == []
    assert gc.isenabled()


def test_run_searches_code_again_only_when_it_changed(monkeypatch):
    searches, search = [], emu._parks_in

    def count(*args):
        searches.append(args)
        return search(*args)

    monkeypatch.setattr(emu, "_parks_in", count)
    uc, searched = make_cpu(0xE3A00001, 0xE3A00001, 0xEAFFFFFE), {}  # mov r0, #1, twice; b .
    for _ in range(2):
        outcome = emu.run(uc, 0x1000, emu.NOWHERE, 5, 0, CODE, searched=searched)
        assert (outcome.parked, outcome.pc, len(searches)) == (True, 0x1008, 1)
    uc.mem_write(0x1004, words(0xEAFFFFFE))
    uc.ctl_remove_cache(0x1000, 0x1008)
    outcome = emu.run(uc, 0x1000, emu.NOWHERE, 5, 0, CODE, searched=searched)
    assert (outcome.parked, outcome.pc, len(searches)) == (True, 0x1004, 2)


def test_run_stops_through_the_callers_own_stop():
    uc, asked = make_cpu(*LOOP), []

    def stop():
        asked.append(1)
        uc.emu_stop()

    assert emu.run(uc, 0x1000, emu.NOWHERE, 0.05, 0, CODE, stop=stop).end is emu.End.STOPPED
    assert asked
