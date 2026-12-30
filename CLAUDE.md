# bootbench

An emulator for ARM firmware, under Unicorn. Start with [README.md](README.md).

## Commands

```sh
uv sync
uv run pytest --cov
uv run pyright
uvx pre-commit run --all-files
```

## Rules

- **Know no board.** What knows a vendor or a part does not belong here. What any ARM
  machine could use does.
- **Never commit firmware.** `.gitignore` covers `*.img` and `*.bin`.

## Working on it

- Comments carry what was learned about Unicorn. Move them with the code.
- A hook on every instruction, or on every memory access, makes a run many times slower. Hook the
  addresses that matter, and answer registers through `window.map_window`.
- Run one emulation at a time when a result depends on timing.
