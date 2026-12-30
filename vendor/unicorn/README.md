# Unicorn, with one fix

This builds [Unicorn](https://github.com/unicorn-engine/unicorn) 2.1.4 from its source release on
PyPI, with `backend-fix.patch` applied. bootbench does not need it, and does not install it.

You need it when both of these are so:

- your computer has an arm64 CPU, such as an Apple silicon Mac, and
- the firmware runs 32-bit NEON code. Some shifts of a 64-bit lane end the whole program with
  `SIGILL` under the release on PyPI.

It takes a C compiler. Put it in front of any command, from the repository's root:

```sh
uv run --with ./vendor/unicorn bootbench run --machine MODULE
```

The fix is proposed to Unicorn as [pull request 2547](https://github.com/unicorn-engine/unicorn/pull/2547).
This folder goes away once a release has it.

Unicorn is under the GNU General Public License, version 2, and so is the patch.
