"""The made-up board, with a kernel of a few instructions on it."""

import gzip
import struct

import pytest

from bootbench import virt
from bootbench.emulator import Emulator
from bootbench.kernel import image as images

MAIN = (
    0xD2A10041,  # mov x1, #0x8020000: the UART
    0x52800D02,  # mov w2, #'h'
    0xB9000022,  # str w2, [x1]
    0x52800D22,  # mov w2, #'i'
    0xB9000022,  # str w2, [x1]
    0x52B08000,  # mov w0, #0x84000000
    0x72800100,  # movk w0, #8: turn the board off
    0xD4000003,  # smc #0
    0x14000000,  # b .
)


MAIN32 = (
    0xE3A01302,  # mov r1, #0x08000000
    0xE2811802,  # add r1, r1, #0x20000: the UART
    0xE3A02068,  # mov r2, #'h'
    0xE5812000,  # str r2, [r1]
    0xE3A02069,  # mov r2, #'i'
    0xE5812000,  # str r2, [r1]
    0xE3A00321,  # mov r0, #0x84000000
    0xE3800008,  # orr r0, r0, #8: turn the board off
    0xE1600070,  # smc #0
    0xEAFFFFFE,  # b .
)


@pytest.fixture
def kernel():
    """An arm64 Image that prints `hi` and turns the board off."""
    start = 0x40
    image = bytearray(0x1000)
    struct.pack_into("<I", image, 0, 0x14000000 | start // 4)  # b start
    struct.pack_into("<Q", image, images.IMAGE_SIZE_AT, len(image))
    image[images.IMAGE_MAGIC_AT : images.IMAGE_MAGIC_AT + 4] = images.ARM64_MAGIC
    struct.pack_into(f"<{len(MAIN)}I", image, start, *MAIN)
    return bytes(image)


def make_zimage():
    """A zImage that prints `hi` and turns the board off."""
    start = images.ZIMAGE_MAGIC_AT + 4
    image = bytearray(0x1000)
    struct.pack_into("<I", image, 0, 0xEA000000 | start // 4 - 2)  # b start
    struct.pack_into("<I", image, images.ZIMAGE_MAGIC_AT, images.ZIMAGE_MAGIC)
    struct.pack_into(f"<{len(MAIN32)}I", image, start, *MAIN32)
    return bytes(image)


def test_a_file_that_is_no_kernel_is_refused(tmp_path):
    (tmp_path / "text").write_text("no kernel")
    with pytest.raises(SystemExit, match="no zImage and no arm64 Image"):
        virt.run(Emulator(), {"kernel": [str(tmp_path / "text")]})


@pytest.mark.parametrize("budget", ["0", "20"])
def test_a_kernel_prints_and_turns_the_board_off(kernel, budget, tmp_path, capsys):
    path = tmp_path / "Image"
    path.write_bytes(kernel)
    virt.run(Emulator(), {"budget": [budget], "kernel": [str(path)]})
    out = capsys.readouterr().out
    assert "\nhi\n" in out
    assert "the kernel turned the board off" in out


def test_a_kernel_unpacks_from_each_form(kernel):
    packed = gzip.compress(kernel)
    wrapped = struct.pack("<4s4sII", b"MZ", b"zimg", 0x40, len(packed)).ljust(0x40, b"\0") + packed
    assert virt.unpacked(kernel) == virt.unpacked(packed) == virt.unpacked(wrapped) == kernel


@pytest.mark.parametrize("wrong", ["budget=abc", "budget=-1", "offset=zz"])
def test_a_number_that_is_none_is_refused(wrong, tmp_path):
    (tmp_path / "zImage").write_bytes(make_zimage())
    name, value = wrong.split("=")
    with pytest.raises(SystemExit, match="an option is wrong"):
        virt.run(Emulator(), {"kernel": [str(tmp_path / "zImage")], name: [value]})


def test_a_packed_kernel_that_is_cut_off_is_refused(kernel, tmp_path):
    (tmp_path / "Image.gz").write_bytes(gzip.compress(kernel)[:-20])
    with pytest.raises(SystemExit, match="Image.gz: "):
        virt.run(Emulator(), {"kernel": [str(tmp_path / "Image.gz")]})


@pytest.mark.parametrize(
    ("options", "message"),
    [({}, "name a kernel"), ({"color": ["red"], "kernel": ["x"]}, "color: this machine takes")],
)
def test_a_wrong_option_is_refused(options, message):
    with pytest.raises(SystemExit, match=message):
        virt.run(Emulator(), options)


def test_a_zimage_runs_on_a_32_bit_cpu(tmp_path, capsys):
    (tmp_path / "zImage").write_bytes(make_zimage())
    virt.run(Emulator(), {"budget": ["20"], "kernel": [str(tmp_path / "zImage")]})
    out = capsys.readouterr().out
    assert "\nhi\n" in out
    assert "the kernel turned the board off" in out


def test_the_uart_raises_its_interrupt_while_it_is_unmasked():
    lines = []
    uart = virt.Uart()
    uart.core = type("Core", (), {"signal": lambda self, irq, level: lines.append(level)})()
    uart.write(uart.DATA, 4, ord("a"))
    uart.write(uart.MASK, 4, uart.TRANSMIT)
    assert uart.read(uart.MASKED, 4) == uart.TRANSMIT
    uart.write(uart.CLEAR, 4, uart.TRANSMIT)
    assert lines == [False, True, False]
