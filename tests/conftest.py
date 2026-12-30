import signal

import pytest

from bootbench import emu


@pytest.fixture(autouse=True)
def sigint():
    """Put back what a run changes for the whole process."""
    before = signal.getsignal(signal.SIGINT)
    yield
    signal.signal(signal.SIGINT, before)
    signal.set_wakeup_fd(-1)
    emu.INTERRUPTED.clear()
