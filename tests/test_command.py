"""The `bootbench` command, with a machine of the test's own."""

import signal
import struct
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

from bootbench import __main__ as command

FIRMWARE = Path(__file__).parent.parent / "examples" / "firmware.py"
# mov r0, #1; b .
PARKS = struct.pack("<2I", 0xE3A00001, 0xEAFFFFFE)


@pytest.fixture
def board(monkeypatch):
    """A machine named `board`, which runs `PARKS` and keeps the options it was given."""

    def run(emulator, options):
        board.options = options
        cpu = emulator.cpu("arm")
        cpu.mem_map(0x1000, 0x1000)
        cpu.mem_write(0x1000, PARKS)
        print(cpu.run(0x1000, code=[(0x1000, 8)]))
        cpu.report()

    board = types.ModuleType("board")
    board.run = run
    monkeypatch.setitem(sys.modules, "board", board)
    return board


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("machine =", "Invalid value"),
        ("probes = 1", "probes: only"),
        ("options = 1", "a table"),
        ("machine = 5", "is a name"),
    ],
)
def test_a_bad_file_is_refused(text, said, tmp_path):
    (tmp_path / "bad.toml").write_text(text)
    with pytest.raises(SystemExit, match=said):
        command.main(["run", str(tmp_path / "bad.toml")])


def test_a_file_names_the_machine_and_its_options(board, tmp_path):
    path = tmp_path / "board.toml"
    path.write_text(
        'machine = "board"\n[options]\nfrom = "rom"\nfuses = ["1=2", "3=4"]\nn = 5\nquiet = true\n'
    )
    command.main(["run", str(path), "from=ram", "more=a=b"])
    assert board.options == {
        "from": ["ram"],
        "fuses": ["1=2", "3=4"],
        "more": ["a=b"],
        "n": ["5"],
        "quiet": ["true"],
    }


def test_a_file_that_is_missing_is_named(board):
    board.run = lambda emulator, options: Path("no/such/image").read_bytes()
    with pytest.raises(SystemExit, match="no/such/image: No such file"):
        command.main(["run", "--machine", "board"])


def test_a_folder_in_place_of_a_file_is_named(board, tmp_path):
    board.run = lambda emulator, options: tmp_path.read_bytes()
    with pytest.raises(SystemExit, match=f"{tmp_path}: Is a directory"):
        command.main(["run", "--machine", "board"])


def test_a_machine_file_can_import_what_is_beside_it(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(sys, "path", list(sys.path))
    (tmp_path / "beside_a_board.py").write_text("NAME = 'found'\n")
    (tmp_path / "board.py").write_text(
        "from __future__ import annotations\n"
        "import dataclasses\n"
        "import beside_a_board\n"
        "@dataclasses.dataclass\n"
        "class Board:\n"
        "    name: str\n"
        "def run(emulator, options):\n"
        "    print(Board(beside_a_board.NAME).name)\n"
    )
    (tmp_path / "board.toml").write_text('machine = "board.py"\n')
    command.main(["run", str(tmp_path / "board.toml")])
    assert capsys.readouterr().out == "found\n"


def test_a_machine_runs_with_the_probes_asked_for(board, capsys):
    command.main(["run", "--machine", "board", "a=1", "--watch", "1004", "--trace", "2", "a=2"])
    assert board.options == {"a": ["1", "2"]}
    assert capsys.readouterr().out.splitlines() == [
        "parked at 0x1004: a branch to itself",
        "trace: 0x1000",
        "hits 0x1004 0",
    ]


def test_a_run_that_a_fault_ends_fails(board):
    def run(emulator, options):
        cpu = emulator.cpu("arm")
        cpu.run(0x1000)

    board.run = run
    with pytest.raises(SystemExit) as ended:
        command.main(["run", "--machine", "board"])
    assert ended.value.code == 1


@pytest.mark.parametrize(
    ("words", "said"),
    [
        ([], "name a machine"),
        (["--machine", "no.such.machine"], "no module no.such.machine"),
        (["--machine", "struct"], "struct is not a machine"),
        (["--machine", "board", "a=1", "b"], "b: not NAME=VALUE"),
        (["--machine", "no/such/file.py"], "no file no/such/file.py"),
        (["--machine", "./board"], "no module ./board"),
        (["no/such/file.toml"], "no/such/file.toml: No such file"),
        (["examples/hello.py"], "--machine examples/hello.py"),
    ],
)
def test_a_run_that_cannot_start_says_why(words, said, board):
    with pytest.raises(SystemExit, match=said):
        command.main(["run", *words])


def test_a_trace_of_nothing_is_refused(board, capsys):
    with pytest.raises(SystemExit):
        command.main(["run", "--machine", "board", "--trace", "-1"])
    assert "invalid positive value" in capsys.readouterr().err


def test_an_import_that_fails_inside_a_machine_is_not_hidden(tmp_path, monkeypatch):
    (tmp_path / "broken_board.py").write_text("import no_such_module\n")
    monkeypatch.syspath_prepend(tmp_path)
    with pytest.raises(ModuleNotFoundError, match="no_such_module"):
        command.main(["run", "--machine", "broken_board"])


def test_ctrl_c_ends_a_loop_that_calls_no_hook(tmp_path):
    (tmp_path / "spins.py").write_text(
        "def run(emulator, options):\n"
        "    cpu = emulator.cpu('arm')\n"
        "    cpu.mem_map(0x1000, 0x1000)\n"
        "    cpu.mem_write(0x1000, bytes.fromhex('010080e2 fdffffea'))\n"  # add r0, r0, #1; b back
        "    print('starts', flush=True)\n"
        "    print(cpu.run(0x1000))\n"
    )
    words = [sys.executable, "-m", "bootbench", "run", "--machine", str(tmp_path / "spins.py")]
    with subprocess.Popen(words, stdout=subprocess.PIPE, text=True) as run:
        try:
            assert run.stdout.readline() == "starts\n"
            time.sleep(0.5)  # into the run
            run.send_signal(signal.SIGINT)
            out, _ = run.communicate(timeout=10)
        finally:
            run.kill()
    assert out == "interrupted\n"


def test_help_adds_what_the_machine_says_of_itself(capsys):
    command.main(["run", "--machine", str(FIRMWARE), "--help"])
    out = capsys.readouterr().out
    assert out.startswith("usage: bootbench run")
    assert "firmware.py takes:" in out
    assert "where the image goes" in out
    assert "%" not in out


@pytest.mark.parametrize("words", [[], ["-h"], ["--help"]])
def test_help_needs_no_command(words, capsys):
    command.main(words)
    assert capsys.readouterr().out.startswith("usage: bootbench run")
