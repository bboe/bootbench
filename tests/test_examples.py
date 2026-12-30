"""The examples do what they say."""

import re
from pathlib import Path

import pytest

from bootbench import __main__ as command

ROOT = Path(__file__).parent.parent
EXAMPLES, README = ROOT / "examples", (ROOT / "README.md").read_text()


@pytest.fixture
def example(capsys):
    """Run an example by name, and return what it printed."""

    def run(name, *words):
        command.main(["run", "--machine", str(EXAMPLES / f"{name}.py"), *words])
        return capsys.readouterr().out

    return run


def test_hello_prints(example):
    assert example("hello").startswith("hello from an emulated board\nparked at 0x80000018")


def test_the_readmes_board_runs(tmp_path, capsys):
    board, printed = re.search(
        r"```python\n(.*?)```\n\n```console\n\$ .*?\n(.*?)```", README, re.DOTALL
    ).groups()
    (tmp_path / "board.py").write_text(board)
    command.main(["run", "--machine", str(tmp_path / "board.py")])
    assert capsys.readouterr().out == printed
