"""The emulator stands alone: a machine is given to it by name, and it needs none."""

import ast
import sys
from pathlib import Path

import pytest

import bootbench

ROOT = Path(bootbench.__file__).parent


@pytest.mark.parametrize(
    "path", sorted(ROOT.rglob("*.py")), ids=lambda path: str(path.relative_to(ROOT))
)
def test_a_module_imports_only_what_the_package_declares(path):
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and not node.level:
            found.add(node.module.split(".")[0])
    assert found <= sys.stdlib_module_names | {"capstone", "unicorn"}
