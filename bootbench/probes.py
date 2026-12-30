"""What a run reports to debug it: writes, reads, calls and hits, each with the pc.

Each probe is asked for by an option and adds its hook then, so a run with none
pays nothing. A hook on reads or on writes sends every load and store through Unicorn's
slow path, whatever its range, so a run with `--read` or `--wrote` is slower.
"""

import collections

import unicorn
import unicorn.arm64_const as A64
import unicorn.arm_const as A


class Probes:
    """The probes on one CPU."""

    def __init__(self, uc: unicorn.Uc) -> None:
        self.uc = uc
        arm64 = uc.ctl_get_arch() == unicorn.UC_ARCH_ARM64
        self.pc_reg = A64.UC_ARM64_REG_PC if arm64 else A.UC_ARM_REG_PC
        self.lr_reg = A64.UC_ARM64_REG_LR if arm64 else A.UC_ARM_REG_LR
        self.args = (
            [A64.UC_ARM64_REG_X0 + n for n in range(6)]
            if arm64
            else [A.UC_ARM_REG_R0 + n for n in range(6)]
        )
        self.hits: collections.Counter[int] = collections.Counter()
        self.watched: list[int] = []
        self.trace: collections.deque[int] = collections.deque()
        # How often each address that `reads` watches was read.
        self.read_counts: collections.Counter[int] = collections.Counter()

    def pc(self) -> int:
        return self.uc.reg_read(self.pc_reg)

    def peek(self, at: int) -> None:
        """Print `lr` and the first six arguments each time `at` is reached."""

        def hook(uc: unicorn.Uc, addr: int, size: int, data: object) -> None:
            regs = " ".join(f"{uc.reg_read(r):#x}" for r in self.args)
            print(f"PEEK| {addr:#x} lr={uc.reg_read(self.lr_reg):#x} {regs}")

        self.uc.hook_add(unicorn.UC_HOOK_CODE, hook, begin=at, end=at)

    def reads(self, lo: int, hi: int) -> None:
        """Print the first three reads of each address in `lo`-`hi`, with pc and lr."""
        self.uc.hook_add(
            unicorn.UC_HOOK_MEM_READ,
            lambda uc, access, address, size, value, data: self.show_read(address),
            begin=lo,
            end=hi,
        )

    def report(self) -> None:
        if self.trace:
            print("trace:", " ".join(f"{pc:#x}" for pc in self.trace))
        for at in self.watched:
            print("hits", hex(at), self.hits[at])

    def show_read(self, address: int) -> None:
        self.read_counts[address] += 1
        if self.read_counts[address] < 4:
            lr = self.uc.reg_read(self.lr_reg)
            print(f"READ| {address:#x} from pc={self.pc():#x} lr={lr:#x}")

    def show_write(self, address: int, value: int) -> None:
        print(f"WROTE| {value:#x} to {address:#x} from pc={self.pc():#x}")

    def stub(self, at: int, value: int) -> None:
        """Replace the function at `at` with "return value"."""

        def hook(uc: unicorn.Uc, addr: int, size: int, data: object) -> None:
            uc.reg_write(self.args[0], value)
            uc.reg_write(self.pc_reg, uc.reg_read(self.lr_reg))

        print(f"stub: {at:#x} returns {value:#x}")
        self.uc.hook_add(unicorn.UC_HOOK_CODE, hook, begin=at, end=at)

    def trace_last(self, n: int) -> None:
        """Keep the last `n` pcs, with a run of one address collapsed as it arrives.

        A spin executes millions of times; collapsed only at the end, it would push
        everything else out of the ring. It hooks every instruction, which costs
        the JIT its block chaining.
        """
        trace = self.trace = collections.deque(maxlen=n)

        def hook(uc: unicorn.Uc, addr: int, size: int, data: object) -> None:
            if not trace or trace[-1] != addr:
                trace.append(addr)

        self.uc.hook_add(unicorn.UC_HOOK_CODE, hook)

    def unmapped(self) -> None:
        """Print an access outside every mapping, and let it end the run."""

        def hook(
            uc: unicorn.Uc, access: int, addr: int, size: int, value: int, data: object
        ) -> bool:
            print(f"UNMAPPED access {access} at {addr:#x} size {size} pc {self.pc():#x}")
            return False

        self.uc.hook_add(unicorn.UC_HOOK_MEM_UNMAPPED, hook)

    def watch(self, at: int) -> None:
        """Count hits at `at`, to tell whether a routine was reached at all."""
        self.watched.append(at)
        self.uc.hook_add(
            unicorn.UC_HOOK_CODE,
            lambda uc, addr, size, data: self.hits.update([addr]),
            begin=at,
            end=at,
        )

    def wrote(self, lo: int, hi: int) -> None:
        """Print every write in `lo`-`hi`, inclusive, with the pc that made it."""
        self.uc.hook_add(
            unicorn.UC_HOOK_MEM_WRITE,
            lambda uc, access, address, size, value, data: self.show_write(address, value),
            begin=lo,
            end=hi,
        )
