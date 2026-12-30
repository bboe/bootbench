"""The examples do what they say."""

import re
import struct
import tomllib
from pathlib import Path

import pytest

from bootbench import __main__ as command
from bootbench import virt

ROOT = Path(__file__).parent.parent
EXAMPLES, README = ROOT / "examples", (ROOT / "README.md").read_text()
# Waits for bit 5 of the register at 0x10000014, then prints `ok` at 0x10000000.
WAITS = (
    0xE3A00201,  # mov r0, #0x10000000
    0xE5901014,  # wait: ldr r1, [r0, #0x14]
    0xE3110020,  # tst r1, #0x20
    0x0AFFFFFC,  # beq wait
    0xE3A0106F,  # mov r1, #'o'
    0xE5801000,  # str r1, [r0]
    0xE3A0106B,  # mov r1, #'k'
    0xE5801000,  # str r1, [r0]
    0xE3A0100A,  # mov r1, #'\n'
    0xE5801000,  # str r1, [r0]
    0xEAFFFFFE,  # b .
)


@pytest.fixture
def example(capsys):
    """Run an example by name, and return what it printed."""

    def run(name, *words):
        command.main(["run", "--machine", str(EXAMPLES / f"{name}.py"), *words])
        return capsys.readouterr().out

    return run


@pytest.mark.parametrize("name", ["alpine64.toml", "alpine32.toml"])
def test_alpine_gives_only_options_the_board_takes(name):
    config = tomllib.loads((EXAMPLES / name).read_text())
    assert config["machine"] == virt.__name__
    assert config["options"].keys() <= virt.OPTIONS.keys()


def test_chain_starts_the_firmware_the_rom_loaded(example):
    out = example("chain", "--wrote", "40000000")
    assert "WROTE| 0xd2a20000 to 0x40000000 from pc=0x10\n" in out
    assert "into 64-bit code at 0x40000000\n64\nparked at 0x40000020" in out


def test_firmware_refuses_an_image_that_does_not_fit(example, tmp_path):
    (tmp_path / "fw.bin").write_bytes(bytes(0x1001))
    with pytest.raises(SystemExit, match="0x1001 bytes do not fit"):
        example("firmware", f"image={tmp_path / 'fw.bin'}", "at=80000000", "ram=1000")


@pytest.mark.parametrize(
    "wrong",
    [
        "at=zz",
        "at=80000001",
        "answer=5",
        "arch=x86",
        "ram=10",
        "registers=80000000-80000fff",
        "seconds=-1",
    ],
)
def test_firmware_says_what_is_wrong(wrong, example, tmp_path):
    (tmp_path / "fw.bin").write_bytes(bytes(4))
    with pytest.raises(SystemExit, match="an option is wrong"):
        example("firmware", f"image={tmp_path / 'fw.bin'}", "at=80000000", wrong)


def test_firmware_says_what_it_needs(example):
    with pytest.raises(SystemExit, match="needs at and image"):
        example("firmware")


def test_firmware_shows_what_an_image_waits_for(example, tmp_path):
    (tmp_path / "fw.bin").write_bytes(struct.pack(f"<{len(WAITS)}I", *WAITS))
    words = [f"image={tmp_path / 'fw.bin'}", "at=80000000", "uart=10000000", "seconds=0.2"]
    out = example("firmware", *words)
    assert "ok" not in out
    assert "register 0x10000014 was read" in out
    assert example("firmware", *words, "answer=10000014=20").startswith("ok")


def test_hello_prints(example):
    assert example("hello").startswith("hello from an emulated board\nparked at 0x80000018")


def test_the_readme_gives_the_bytes_of_firmware_that_waits():
    octal = "".join(re.findall(r"^\$ printf '(.*)' >", README, re.MULTILINE))
    assert bytes(int(byte, 8) for byte in octal.split("\\")[1:]) == struct.pack("<11I", *WAITS)


def test_the_readmes_board_runs(tmp_path, capsys):
    board, printed = re.search(
        r"```python\n(.*?)```\n\n```console\n\$ .*?\n(.*?)```", README, re.DOTALL
    ).groups()
    (tmp_path / "board.py").write_text(board)
    command.main(["run", "--machine", str(tmp_path / "board.py")])
    assert capsys.readouterr().out == printed
