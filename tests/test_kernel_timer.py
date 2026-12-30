import pytest

from bootbench.kernel import timer
from bootbench.kernel.timer import ENABLE, IMASK, ISTATUS, SLOW, VirtualTimer

RATE = 13_000_000


@pytest.fixture
def clock(monkeypatch):
    """The host's clock, as a list whose one item a test moves on."""
    now = [100.0]
    monkeypatch.setattr(timer.time, "monotonic", lambda: now[0])
    return now


def test_control_reports_the_timer_due_once_the_counter_reaches_cval(clock):
    t = VirtualTimer(RATE, 1000)
    t.write("ctl", ENABLE)
    t.write("cval", 1001)
    assert t.read("ctl") == ENABLE
    t.skip_to(1001)
    assert t.read("ctl") == ENABLE | ISTATUS


def test_counter_runs_slow_and_each_read_moves_it_on(clock):
    t = VirtualTimer(RATE, 0)
    assert t.read("count") == 650
    clock[0] += SLOW
    assert t.read("count") == 1300 + RATE


def test_masked_timer_is_never_due(clock):
    t = VirtualTimer(RATE, 1000)
    t.write("cval", 0)
    t.write("ctl", ENABLE | IMASK)
    assert not t.armed()
    assert not t.due()


def test_skip_never_moves_the_counter_back(clock):
    t = VirtualTimer(RATE, 1000)
    t.skip_to(500)
    assert t.counter() == 1000


def test_tval_counts_from_now_and_is_signed(clock):
    t = VirtualTimer(RATE, 1000)
    t.write("tval", 50)
    assert t.cval == 1050
    assert t.read("tval") == 50
    t.write("tval", -10 & 0xFFFFFFFF)
    assert t.cval == 990
