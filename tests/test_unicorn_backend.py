"""The build backend of the vendored Unicorn, which patches the sources it builds."""

import importlib.util
from pathlib import Path

import pytest

BACKEND = Path(__file__).parent.parent / "vendor" / "unicorn" / "backend.py"
DIFF = """\
--- a/src/one.c
+++ b/src/one.c
@@ -1,3 +1,4 @@
 first
-second
+2nd
+2nd and a half
 third
--- a/src/two.c
+++ b/src/two.c
@@ -1,1 +1,2 @@
 only
+more
"""


@pytest.fixture
def backend():
    spec = importlib.util.spec_from_file_location("backend", BACKEND)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def source(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/one.c").write_text("zero\nfirst\nsecond\nthird\n")
    (tmp_path / "src/two.c").write_text("only\n")
    return tmp_path


def test_a_diff_is_applied_to_each_file_it_names(backend, source):
    backend.apply(source, DIFF)
    assert (source / "src/one.c").read_text() == "zero\nfirst\n2nd\n2nd and a half\nthird\n"
    assert (source / "src/two.c").read_text() == "only\nmore\n"


@pytest.mark.parametrize("text", ["first\nthird\n", "first\nsecond\nthird\n" * 2])
def test_a_hunk_that_does_not_match_exactly_once_is_refused(text, backend, source):
    (source / "src/one.c").write_text(text)
    with pytest.raises(RuntimeError, match="does not match src/one.c once"):
        backend.apply(source, DIFF)
    assert (source / "src/one.c").read_text() == text
