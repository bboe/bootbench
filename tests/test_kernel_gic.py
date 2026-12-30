from bootbench.kernel.gic import EOIR, IAR, ICENABLER, ISENABLER, ITARGETSR, SPURIOUS, Gic


def make_gic(*enabled):
    gic = Gic()
    gic.enabled = set(enabled)
    return gic


def test_a_held_line_pends_again_once_its_interrupt_ends():
    gic = make_gic(40)
    gic.drive(40, True)
    gic.latch()
    irq = gic.cpu_interface.read(IAR, 4)
    gic.latch()
    assert gic.pending == []
    gic.cpu_interface.write(EOIR, 4, irq)
    gic.latch()
    assert gic.pending == [40]


def test_a_line_let_go_is_no_longer_pending():
    gic = make_gic(40)
    gic.drive(40, True)
    gic.latch()
    gic.drive(40, False)
    assert gic.pending == []
    assert gic.lines == set()


def test_a_line_that_is_not_enabled_does_not_pend():
    gic = make_gic()
    gic.drive(40, True)
    gic.latch()
    assert gic.pending == []


def test_a_pending_interrupt_waits_while_it_is_disabled():
    gic = make_gic(40, 41)
    gic.pend(40)
    gic.pend(41)
    gic.distributor.write(ICENABLER + 4, 4, 1 << 8)
    assert gic.cpu_interface.read(IAR, 4) == 41
    gic.cpu_interface.write(EOIR, 4, 41)
    assert not gic.signals()
    assert gic.cpu_interface.read(IAR, 4) == SPURIOUS
    gic.distributor.write(ISENABLER + 4, 4, 1 << 8)
    assert gic.signals()


def test_acknowledge_with_nothing_pending_is_spurious():
    gic = make_gic()
    assert gic.cpu_interface.read(IAR, 4) == SPURIOUS
    assert gic.active == []


def test_an_active_interrupt_keeps_the_gic_from_signaling():
    gic = make_gic(40, 41)
    gic.pend(40)
    gic.pend(41)
    assert gic.signals()
    gic.cpu_interface.read(IAR, 4)
    assert not gic.signals()
    gic.cpu_interface.write(EOIR, 4, 40)
    assert gic.signals()


def test_an_enable_write_leaves_the_other_registers_of_the_bank_alone():
    gic = make_gic()
    gic.distributor.write(ISENABLER, 4, 1 << 27)
    gic.distributor.write(ISENABLER + 4, 4, 1 << 1)
    assert gic.enabled == {27, 33}
    gic.distributor.write(ICENABLER + 4, 4, 0xFFFFFFFF)
    assert gic.enabled == {27}


def test_banked_targets_read_as_cpu_0():
    assert Gic().distributor.read(ITARGETSR, 4) == 0x01010101


def test_enables_read_back_as_a_kernel_saves_them():
    gic = make_gic()
    gic.distributor.write(ISENABLER + 0x14, 4, 1 << 4)  # SPI 132 is ID 164
    gic.distributor.write(ISENABLER + 0x14, 4, 1 << 6)
    saved = gic.distributor.read(ISENABLER + 0x14, 4)
    assert saved == gic.distributor.read(ICENABLER + 0x14, 4) == 1 << 4 | 1 << 6
    gic.distributor.write(ICENABLER + 0x14, 4, 0xFFFFFFFF)
    assert gic.distributor.read(ISENABLER + 0x14, 4) == 0
    gic.distributor.write(ISENABLER + 0x14, 4, saved)
    assert gic.enabled == {164, 166}


def test_registers_that_are_not_modeled_are_left_to_others():
    gic = make_gic()
    assert gic.distributor.read(0, 4) is None
    assert gic.cpu_interface.read(0, 4) is None
