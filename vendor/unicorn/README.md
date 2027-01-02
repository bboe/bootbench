# Unicorn, with two fixes

This builds [Unicorn](https://github.com/unicorn-engine/unicorn) 2.1.4 from its source release on
PyPI, with two patches applied. bootbench does not need it, and does not install it.

A kernel boots faster on it. On an Apple silicon Mac, Alpine's 64-bit boot went from 17.6 to
12.5 s, and its 32-bit boot from 15.1 to 8.6 s.

You need it when both of these are so:

- your computer has an arm64 CPU, such as an Apple silicon Mac, and
- the firmware runs 32-bit NEON code. Some shifts of a 64-bit lane end the whole program with
  `SIGILL` under the release on PyPI.

It takes a C compiler. Put it in front of any command, from the repository's root:

```sh
uv run --with ./vendor/unicorn bootbench run --machine MODULE
```

- `backend-fix.patch` is for the `SIGILL`. It is proposed to Unicorn as
  [pull request 2547](https://github.com/unicorn-engine/unicorn/pull/2547).
- `stop-fix.patch` makes a stop from another thread land where a block starts. bootbench then
  needs no hook on every block, which is what makes a kernel faster. Part of it is by
  rerednawyerg, who proposed much the same in pull requests
  [2427](https://github.com/unicorn-engine/unicorn/pull/2427),
  [2505](https://github.com/unicorn-engine/unicorn/pull/2505) and
  [2506](https://github.com/unicorn-engine/unicorn/pull/2506). The patch says what differs.

This folder goes away once a release has both.

Unicorn is under the GNU General Public License, version 2, and so are the patches.
