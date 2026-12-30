"""Run a machine, a module that knows a board, on CPUs this package gives it.

    bootbench run --machine MODULE [probes] [NAME=VALUE ...]
    bootbench run FILE.toml [probes] [NAME=VALUE ...]

MODULE is a module's name, or the path of a Python file. A TOML file names it in `machine`,
and gives the machine's options in the table `options`. A `machine` that is a Python file is
found from the TOML file's folder. Each NAME=VALUE is an option of the machine, and takes the
place of the file's. One given again adds a value.
`run --machine MODULE --help` lists what that machine takes.
"""

import argparse
import importlib
import importlib.metadata
import importlib.util
import os
import signal
import sys
import threading
import tomllib
from collections.abc import Sequence
from pathlib import Path
from types import FrameType, ModuleType
from typing import Any

from . import emu
from .emulator import Emulator
from .probes import Probes

# What a TOML file gives an option.
type Toml = dict[str, Any] | list[Any] | str | float


def catch_interrupts() -> None:
    """Have Ctrl-C end the run.

    Python calls a signal's handler between two steps of its own code, and there is none
    while Unicorn runs a loop that calls no hook. So a thread waits for the signal too.
    """
    signal.signal(signal.SIGINT, interrupt)
    reader, writer = os.pipe()
    os.set_blocking(writer, False)
    signal.set_wakeup_fd(writer, warn_on_full_buffer=False)
    threading.Thread(args=(reader,), daemon=True, target=end_runs).start()


def end_runs(reader: int) -> None:
    """End the run at each SIGINT that `reader` gives."""
    while signals := os.read(reader, 1):
        if signals[0] == signal.SIGINT:
            emu.interrupt(None, None)


def hexint(value: str) -> int:
    return int(value, 16)


def interrupt(signum: int, frame: FrameType | None) -> None:
    """End the run at the first Ctrl-C, so the machine still writes what it was asked to.

    A second one ends the program: what a machine does between runs does not stop at the first.
    """
    signal.signal(signal.SIGINT, signal.default_int_handler)
    emu.interrupt(signum, frame)


def load(name: str) -> ModuleType:
    """The machine `name`, a module or a Python file, which must have a `run`."""
    missing = f"no module {name}: is it installed? A file is named by its path, with its .py"
    if name.startswith(".") and not name.endswith(".py"):
        raise SystemExit(missing)  # Python would take it as relative to a package
    try:
        machine = load_file(Path(name)) if name.endswith(".py") else importlib.import_module(name)
    except ModuleNotFoundError as e:
        if e.name is None or not f"{name}.".startswith(f"{e.name}."):
            raise  # the machine is there, and something it imports is not
        raise SystemExit(missing) from None
    if not callable(getattr(machine, "run", None)):
        raise SystemExit(f"{name} is not a machine: it has no `run`")
    return machine


def load_file(path: Path) -> ModuleType:
    """The Python file at `path`, as a module."""
    if not path.is_file():
        raise SystemExit(f"no file {path}")
    spec = importlib.util.spec_from_file_location(f"machine_{path.stem}", path)
    assert spec is not None and spec.loader is not None, "a `.py` file has a loader"
    module = importlib.util.module_from_spec(spec)
    # As for a script: the module can be found by its name, and what is beside it imported.
    sys.modules[spec.name] = module
    sys.path.append(str(path.resolve().parent))
    spec.loader.exec_module(module)
    return module


def main(argv: Sequence[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] in ([], ["-h"], ["--help"]):
        parser().print_help()
        return
    args = parser().parse_intermixed_args(argv)
    words = list(args.words)
    name: str | None = None
    options: dict[str, list[str]] = {}
    if words and "=" not in words[0]:
        name, options = read(Path(words.pop(0)))
    options |= named(words)
    name = args.machine or name
    if name is None and not args.help:
        raise SystemExit("name a machine: --machine MODULE, or a file that has one")
    machine = None if name is None else load(name)
    if args.help:
        parser().print_help()
        if machine is not None and hasattr(machine, "describe"):
            print(f"\n{name} takes:\n\n{machine.describe()}")
        return
    assert machine is not None
    catch_interrupts()
    emulator = Emulator(
        lambda probes: probe(probes, args), lambda probes: probe_first(probes, args)
    )
    try:
        machine.run(emulator, options)
    except OSError as e:
        if e.filename is None:
            raise
        raise SystemExit(f"{e.filename}: {e.strerror}") from None
    if emulator.faulted:
        raise SystemExit(1)


def named(words: Sequence[str]) -> dict[str, list[str]]:
    """Each `NAME=VALUE` of `words`, with every value a name was given."""
    options: dict[str, list[str]] = {}
    for word in words:
        name, equals, value = word.partition("=")
        if not name or not equals:
            raise SystemExit(f"{word}: not NAME=VALUE")
        options.setdefault(name, []).append(value)
    return options


def pair(value: str) -> tuple[int, int]:
    """`ADDR=VALUE`: the address hex, the value in its own base. A value left out is 0."""
    at, _, word = value.partition("=")
    return int(at, 16), int(word or "0", 0)


def parser() -> argparse.ArgumentParser:
    out = argparse.ArgumentParser(
        add_help=False,
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        prog="bootbench",
        usage="%(prog)s run [FILE.toml] [--machine MODULE] [probes] [NAME=VALUE ...]",
    )
    out.add_argument("command", choices=["run"], help=argparse.SUPPRESS)
    out.add_argument("words", help=argparse.SUPPRESS, nargs="*")
    out.add_argument("-h", "--help", action="store_true", help="show this, and the machine's own")
    out.add_argument("--machine", help="the module to run", metavar="MODULE")
    many: dict[str, Any] = {"action": "append", "default": []}
    probes = out.add_argument_group("probes, which can each be given again")
    probes.add_argument(
        "--peek", help="report lr and the arguments there", metavar="ADDR", type=hexint, **many
    )
    probes.add_argument(
        "--read", help="report the first reads there", metavar="ADDR[-END]", type=span, **many
    )
    probes.add_argument(
        "--stub",
        help="return the value in place of the function there, on the first CPU",
        metavar="ADDR=VALUE",
        type=pair,
        **many,
    )
    probes.add_argument("--watch", help="count the hits there", metavar="ADDR", type=hexint, **many)
    probes.add_argument(
        "--wrote", help="report writes there", metavar="ADDR[-END]", type=span, **many
    )
    out.add_argument(
        "--trace", default=0, help="keep the first CPU's last N pcs", metavar="N", type=positive
    )
    version = importlib.metadata.version("bootbench")
    out.add_argument("--version", action="version", version=f"bootbench {version}")
    return out


def positive(value: str) -> int:
    if (number := int(value)) <= 0:
        raise ValueError
    return number


def probe(probes: Probes, args: argparse.Namespace) -> None:
    """Add the probes that every CPU of the run gets."""
    for lo, hi in args.read:
        probes.reads(lo, hi)
    for lo, hi in args.wrote:
        probes.wrote(lo, hi)
    for at in args.watch:
        probes.watch(at)
    for at in args.peek:
        probes.peek(at)


def probe_first(probes: Probes, args: argparse.Namespace) -> None:
    """Add the probes that only the first CPU gets."""
    if args.trace:
        probes.trace_last(args.trace)
    for at, value in args.stub:
        probes.stub(at, value)


def read(path: Path) -> tuple[str | None, dict[str, list[str]]]:
    """The machine that the file at `path` names, if it does, and the options it gives."""
    if path.suffix == ".py":
        raise SystemExit(f"{path} is a machine: --machine {path}")
    try:
        contents = tomllib.loads(path.read_text())
    except OSError as e:
        raise SystemExit(f"{path}: {e.strerror}") from None
    except ValueError as e:
        raise SystemExit(f"{path}: {e}") from None
    if unknown := sorted(contents.keys() - {"machine", "options"}):
        raise SystemExit(f"{path}: {', '.join(unknown)}: only `machine` and `options` go here")
    options: Toml = contents.get("options", {})
    if not isinstance(options, dict):
        raise SystemExit(f"{path}: `options` is a table")
    machine: Toml | None = contents.get("machine")
    if not isinstance(machine, str | None):
        raise SystemExit(f"{path}: `machine` is a name, in quotes")
    if machine is not None and machine.endswith(".py"):
        machine = str(path.parent / machine)
    return machine, {name: strings(value) for name, value in options.items()}


def span(value: str) -> tuple[int, int]:
    """`START-END`, hex, as an inclusive range, or `ADDR` for the word there."""
    start, _, end = value.partition("-")
    lo = int(start, 16)
    hi = int(end, 16) if end else lo + 3
    if hi < lo:  # Unicorn would take it as every address
        raise ValueError
    return lo, hi


def strings(value: Toml) -> list[str]:
    """What a file gives an option, as a command line would: a word for each value."""
    if isinstance(value, list):
        return [word for item in value for word in strings(item)]
    return [str(value).lower() if isinstance(value, bool) else str(value)]


if __name__ == "__main__":
    main()
