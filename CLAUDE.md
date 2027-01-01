# bootbench

An emulator for ARM firmware, under Unicorn, that is given its board as a Python module. Start
with [README.md](README.md), then [docs/machines.md](docs/machines.md).

## Commands

```sh
uv sync
uv run pytest --cov
uv run pyright
uvx pre-commit run --all-files
uv run bootbench run --machine examples/hello.py
```

A tag `vX.Y.Z` publishes to PyPI. It has to match the version in `pyproject.toml`.

## Rules

- **Know no board.** What knows a vendor or a part goes in a machine, and not here.
  What any ARM machine could use goes here.
- **A machine needs to import nothing of this package.** It goes by the names in
  `docs/machines.md`. A change to one of them breaks other people's machines. The examples import
  `Emulator` only to annotate `run`.
- **Never commit firmware.** `.gitignore` covers `*.img` and `*.bin`.

## Working on it

- Comments carry what was learned about Unicorn. Move them with the code.
- A hook on every instruction, or on every memory access, makes a run many times slower. Hook the
  addresses that matter, and answer registers through `map_registers`.
- Hooks that change while a run is inside a hook disturb it. Change them between slices.
- Run one emulation at a time when a result depends on timing.
