import struct
import time

import pytest
import unicorn.arm64_const as A
from kernel_machine import (
    GICC,
    GICD,
    HIGH64,
    RAM,
    RATE,
    RESET,
    TIMER_IRQ,
    TIMER_LINE,
    TREE,
    Board,
    Tables64,
    make_cpu64,
    make_tree,
)

from bootbench import emu, fdt
from bootbench.kernel import SLICE
from bootbench.kernel import image as images
from bootbench.sysregs import SYSREG, VBAR_EL1

ENTRY, START, VECTORS, IRQ_EL1H = RAM, 0x40, 0x800, 0x280
IRQ_HANDLER = (
    0xB9400C24,  # ldr w4, [x1, #0xc]: acknowledge
    0xD53BE325,  # mrs x5, cntv_ctl_el0
    0xD51BE33F,  # msr cntv_ctl_el0, xzr
    0xB9001024,  # str w4, [x1, #0x10]: end of interrupt
    0xB9000043,  # str w3, [x2]: the board's reset
    0x14000000,  # b .
)
# x0 is the distributor, x1 the CPU interface and x2 the reset. The kernel sleeps
# with IRQs masked, as Linux's idle loop does, and takes the IRQ once it unmasks them.
MAIN = (
    0x52A10003,  # mov w3, #0x8000000
    0xB9010003,  # str w3, [x0, #0x100]: enable interrupt 27
    0x52800C83,  # mov w3, #100
    0xD51BE303,  # msr cntv_tval_el0, x3
    0x52800023,  # mov w3, #1
    0xD51BE323,  # msr cntv_ctl_el0, x3
    0xD503207F,  # wfi
    0xD50342FF,  # msr daifclr, #2
    0x14000000,  # b .
)


def make_kernel():
    """A kernel that runs at `HIGH64`, with its MMU on and its device tree at `TREE`."""
    cpu = make_cpu64()
    uc = cpu.uc
    image = bytearray(0x1000)
    struct.pack_into("<Q", image, images.IMAGE_SIZE_AT, len(image))
    image[images.IMAGE_MAGIC_AT : images.IMAGE_MAGIC_AT + 4] = images.ARM64_MAGIC
    struct.pack_into(f"<{len(MAIN)}I", image, START, *MAIN)
    struct.pack_into(f"<{len(IRQ_HANDLER)}I", image, VECTORS + IRQ_EL1H, *IRQ_HANDLER)
    uc.mem_write(ENTRY, bytes(image))
    uc.mem_write(TREE, make_tree())
    tables = Tables64(uc)
    tables.map_gigabyte(0, 0)
    tables.map_gigabyte(HIGH64, RAM)
    tables.turn_on()
    uc.reg_write(SYSREG, (*VBAR_EL1, HIGH64 + VECTORS))
    for n, value in enumerate((GICD, GICC, RESET)):
        uc.reg_write(A.UC_ARM64_REG_X0 + n, value)
    return model(cpu)


def model(cpu):
    board = Board(cpu)
    return cpu.kernel64(TREE, ENTRY, attach=board.attach, wire=board.wire)


def run(kernel, begin):
    """Run the kernel in slices, as a machine does, until it cannot go on."""
    deadline = emu.Deadline(5)
    while not deadline.over():
        started = time.monotonic()
        kernel.cpu.run(begin, 0, at_block=True, exits=kernel.exits, seconds=SLICE)
        if not kernel.resume(time.monotonic() - started < SLICE):
            return
        begin = kernel.exceptions.pc()


def test_a_device_line_wakes_a_powered_down_core_though_it_is_not_enabled():
    kernel = make_kernel()
    kernel.signal(40, True)
    assert kernel.stop.asked_for
    assert kernel.wake()


def test_a_kernel_with_no_timer_armed_cannot_go_on_from_idle(capsys):
    kernel = make_kernel()
    assert not kernel.resume(idle=True)
    assert "KERNEL| idle with no timer armed" in capsys.readouterr().out
    assert not kernel.wake()


def test_a_timer_interrupt_is_taken_where_the_kernel_unmasks_it():
    kernel = make_kernel()
    run(kernel, HIGH64 + START)
    assert kernel.reset
    assert kernel.irqs == 1
    # What the acknowledge read, and the control register with the timer due.
    assert kernel.uc.reg_read(A.UC_ARM64_REG_X4) == TIMER_IRQ
    assert kernel.uc.reg_read(A.UC_ARM64_REG_X5) == 5
    assert (
        kernel.uc.reg_read(A.UC_ARM64_REG_ELR_EL1)
        == HIGH64 + START + 4 * MAIN.index(0xD50342FF) + 4
    )


def test_a_timer_that_is_no_longer_due_leaves_no_interrupt_pending():
    kernel = make_kernel()
    kernel.gic.enabled.add(TIMER_IRQ)
    kernel.gic.pend(TIMER_IRQ)
    kernel.resume(idle=False)
    assert kernel.gic.pending == []


def test_an_image_with_no_header_has_no_exits(capsys):
    cpu = make_cpu64()
    cpu.mem_write(TREE, make_tree())
    kernel = model(cpu)
    assert kernel.unmask_exits() == frozenset()
    assert "no arm64 Image header with a size" in capsys.readouterr().out


def test_deep_idle_wakes_by_a_timer_of_the_boards():
    kernel = make_kernel()
    before = kernel.timer.counter()
    kernel.devices.due = before + RATE  # a second from now
    assert kernel.wake()
    assert kernel.timer.counter() - before >= RATE
    assert kernel.gic.lines == {TIMER_LINE}


@pytest.mark.parametrize(("rate", "expected"), [(None, 62_500_000), (RATE, RATE)])
def test_the_counters_rate_is_the_trees_or_else_the_cpus(rate, expected):
    cpu = make_cpu64()
    tree = make_tree()
    if rate is None:
        tree = tree.replace(b"clock-frequency\0", b"other-frequency\0")
    cpu.mem_write(TREE, tree)
    kernel = model(cpu)
    assert kernel.timer.rate == expected


def test_the_kernel_sees_one_cpu():
    kernel = make_kernel()
    (size,) = struct.unpack(">I", kernel.uc.mem_read(TREE + 4, 4))
    nodes = fdt.nodes(bytes(kernel.uc.mem_read(TREE, size)))
    assert [path for path in nodes if "cpu@" in path] == ["/cpus/cpu@0"]
