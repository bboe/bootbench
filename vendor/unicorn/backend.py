"""Unicorn 2.1.4 from its PyPI sdist, with two patches applied.

`backend-fix.patch`: 2.1.4's arm64 JIT backend encodes a 64-bit vector of one 64-bit lane with the
vector form, which is unallocated, and the host faults on it. QEMU expands a
32-bit guest's NEON `vshl.u64 d, d, d` that way, so a 32-bit process under a
64-bit kernel died of SIGILL. Upstream QEMU uses the scalar form; so does the
patch, which is proposed as https://github.com/unicorn-engine/unicorn/pull/2547.

`stop-fix.patch`: a stop from another thread is exact. The patch says where it comes from.

Only the arm and aarch64 guests are built, which is all the emulator runs.
"""

import hashlib
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from pathlib import Path

HUNK = re.compile(r"^@@ .* @@\n", re.MULTILINE)
PATCHES = [Path(__file__).with_name(f"{name}-fix.patch") for name in ("backend", "stop")]
SDIST = (
    "https://files.pythonhosted.org/packages/b2/1b/"
    "b4248aa8422e86de690cf8e85cf8feae4c33405a097d1ebe71570bdaa6f5/unicorn-2.1.4.tar.gz"
)
SHA256 = "00567a70e323f749b419cd86bee4f9115beab7ebba32194581c090cbb7c59cff"


def apply(root, patch):
    """Apply a unified diff whose every hunk matches its file exactly once."""
    for section in re.split(r"^--- ", patch, flags=re.MULTILINE)[1:]:
        name = re.search(r"^\+\+\+ b/(\S+)", section, re.MULTILINE).group(1)
        path = root / name
        text = path.read_text()
        for hunk in HUNK.split(section)[1:]:
            lines = hunk.splitlines(keepends=True)
            old = "".join(line[1:] for line in lines if line[0] in " -")
            new = "".join(line[1:] for line in lines if line[0] in " +")
            if text.count(old) != 1:
                raise RuntimeError(f"a hunk does not match {name} once")
            text = text.replace(old, new)
        path.write_text(text)


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    # Only a build has setuptools: a test imports this module without it.
    from setuptools import build_meta

    wheel_directory = os.path.abspath(wheel_directory)
    with tempfile.TemporaryDirectory() as work:
        root = unpack(Path(work))
        for patch in PATCHES:
            apply(root, patch.read_text())
        prebuild(root)
        here = os.getcwd()
        os.chdir(root)
        try:
            return build_meta.build_wheel(wheel_directory, config_settings)
        finally:
            os.chdir(here)


def get_requires_for_build_wheel(config_settings=None):
    return ["setuptools>=64", "setuptools-scm", "cmake", "ninja", "pkgconf"]


def prebuild(root):
    """Build the library into `prebuilt/`, which the sdist's setup.py takes instead of building."""
    source = root / "src"
    build = source / "build"
    subprocess.check_call(
        ["cmake", "-B", build, "-S", source, "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release"]
        + ["-DUNICORN_BUILD_TESTS=off", "-DUNICORN_ARCH=arm;aarch64"]
    )
    subprocess.check_call(["cmake", "--build", build])
    prebuilt = root / "prebuilt"
    prebuilt.mkdir(exist_ok=True)
    for name in ("libunicorn.so.2", "libunicorn.2.dylib", "libunicorn.a"):
        if (build / name).exists():
            shutil.copy(build / name, prebuilt / name)


def unpack(work):
    request = urllib.request.Request(SDIST, headers={"User-Agent": "unicorn-build"})
    data = urllib.request.urlopen(request).read()
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise RuntimeError(f"{SDIST} does not hash to {SHA256}")
    archive = work / "unicorn.tar.gz"
    archive.write_bytes(data)
    with tarfile.open(archive) as tar:
        tar.extractall(work, filter="data")
    return work / "unicorn-2.1.4"
