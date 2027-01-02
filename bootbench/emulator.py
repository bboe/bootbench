"""What a machine runs on: the CPUs it asks for, each with its memory, registers and stops.

A machine is a module that knows a board. It builds its CPUs through the `Emulator`
it is given, and needs to import nothing of this package: it goes by the names here alone.
"""

import ctypes
import functools
from collections.abc import Callable, Collection, Iterable
from typing import Any

import unicorn
import unicorn.arm64_const as A64
import unicorn.arm_const as A

from . import blockstop, cp15, emu, kernel, ram
from .cpu import EXCP_SMC, EXCP_UDEF, THUMB, WarmReset, WideMoves, gicv3_cpu_interface, map_page
from .el3 import CP_SCR_EL3, HCR_EL2, HCR_RW, SCR_NS, SCR_RW, El3
from .probes import Probes
from .protocols import Attach, Registers, Smc, Wire
from .sysregs import EL1H_MASKED
from .window import map_window

type AddProbes = Callable[[Probes], None]
# Takes the outcome of each run.
type Note = Callable[[emu.Outcome], None]

ARCHITECTURES = {"arm": unicorn.UC_ARCH_ARM, "arm64": unicorn.UC_ARCH_ARM64}
# What a core is when a machine names no model.
DEFAULT_MODELS = {"arm": "cortex-a7", "arm64": "cortex-a57"}
FEATURES = {"arm": ("gicv3", "rmr", "wide-moves"), "arm64": ("el1",)}
MODELS = {
    ("arm", "cortex-a7"): A.UC_CPU_ARM_CORTEX_A7,
    ("arm64", "cortex-a57"): A64.UC_CPU_ARM64_A57,
    ("arm64", "max"): A64.UC_CPU_ARM64_MAX,
}
# The registers a machine names, by architecture. Unicorn's numbers for some are not in line.
NAMES = {
    "arm": {
        **{f"r{n}": A.UC_ARM_REG_R0 + n for n in range(13)},
        "cpsr": A.UC_ARM_REG_CPSR,
        "lr": A.UC_ARM_REG_LR,
        "pc": A.UC_ARM_REG_PC,
        "sp": A.UC_ARM_REG_SP,
        "spsr": A.UC_ARM_REG_SPSR,
    },
    "arm64": {
        **{f"x{n}": A64.UC_ARM64_REG_X0 + n for n in range(29)},
        "cpacr_el1": A64.UC_ARM64_REG_CPACR_EL1,
        "pc": A64.UC_ARM64_REG_PC,
        "pstate": A64.UC_ARM64_REG_PSTATE,
        "sp": A64.UC_ARM64_REG_SP,
        "x29": A64.UC_ARM64_REG_X29,
        "x30": A64.UC_ARM64_REG_X30,
    },
}
# As `emu.NOWHERE`, for a 64-bit run.
NOWHERE64 = 0xFFFFFFFFFFFFFFF0
PAGE = 0x1000
# The system registers a machine names, which Unicorn reads by their encoding.
SYSTEM: dict[str, tuple[int, dict[str, cp15.Cp15]]] = {
    "arm": (cp15.CP15, {"sctlr": cp15.SCTLR, "ttbr0": cp15.TTBR0}),
    "arm64": (A64.UC_ARM64_REG_CP_REG, {}),
}


class Trap(int):
    """An exception that the CPU reports and does not take, by QEMU's number for it."""

    @property
    def smc(self) -> bool:
        return self == EXCP_SMC

    @property
    def undefined(self) -> bool:
        return self == EXCP_UDEF


class Cpu:
    """One CPU. A device model can use it as the memory its DMA reaches.

    `features` names what the machine's part has and Unicorn lacks: `el1`, a 64-bit
    start in EL1 with interrupts masked, as firmware leaves a kernel, `gicv3`, the
    interrupt controller's registers in CP15, `rmr`, a warm reset into 64-bit code,
    and `wide-moves`, the 64-bit coprocessor moves.
    """

    def __init__(
        self,
        arch: str,
        model: str | None = None,
        features: Collection[str] = (),
        note: Note = lambda outcome: None,
    ) -> None:
        if arch not in ARCHITECTURES:
            raise ValueError(f"no architecture {arch}: {' or '.join(ARCHITECTURES)}")
        model = model or DEFAULT_MODELS[arch]
        if (arch, model) not in MODELS:
            known = " or ".join(name for each, name in MODELS if each == arch)
            raise ValueError(f"no {arch} model {model}: {known}")
        for feature in features:
            if feature not in FEATURES[arch]:
                known = ", ".join(FEATURES[arch])
                raise ValueError(f"no CPU feature {feature} for {arch}: {known}")
        self.note = note
        # Whether a hook was added that code translated before it does not call.
        self.hooked = False
        self.names = NAMES[arch]
        self.system_reg, self.system = SYSTEM[arch]
        self.nowhere = emu.NOWHERE if arch == "arm" else NOWHERE64
        self.uc = uc = unicorn.Uc(ARCHITECTURES[arch], unicorn.UC_MODE_ARM)
        uc.ctl_set_cpu_model(MODELS[arch, model])
        self.probes = Probes(uc)
        self.searched: emu.Searched = {}
        # What `share_memory` made, which must outlive the mappings.
        self.shared: list[ctypes.Array[ctypes.c_char]] = []
        # Stays None on a part that has no such reset.
        self.warm_reset: WarmReset | None = None
        self.wide_moves: WideMoves | None = None
        for feature in features:
            self._add(feature)

    def _add(self, feature: str) -> None:
        match feature:
            case "el1":
                self.uc.reg_write(self.system_reg, (*CP_SCR_EL3, SCR_NS | SCR_RW))
                self.uc.reg_write(self.system_reg, (*HCR_EL2, HCR_RW))
                self.write("pstate", EL1H_MASKED)
            case "gicv3":
                gicv3_cpu_interface(self.uc)
            case "rmr":
                self.warm_reset = WarmReset()
                self.uc.hook_add(unicorn.UC_HOOK_INSN_INVALID, self.warm_reset.on_invalid)
            case _:
                self.wide_moves = WideMoves()
                self.uc.hook_add(unicorn.UC_HOOK_INSN_INVALID, self.wide_moves.on_invalid)

    def _check_free(self, start: int, size: int) -> None:
        """Refuse a range that cannot be mapped, which Unicorn does with less to go by."""
        whole_pages(start, size)
        for begin, end, _ in self.uc.mem_regions():
            if begin < start + size and start <= end:
                raise ValueError(f"{size:#x} bytes at {start:#x}: {begin:#x}-{end:#x} is mapped")

    def _system(self, name: str) -> cp15.Cp15:
        if (register := self.system.get(name)) is None:
            known = ", ".join([*self.names, *self.system])
            raise ValueError(f"no register {name}: {known}")
        return register

    @functools.cached_property
    def block_stop(self) -> blockstop.BlockStop:
        return blockstop.BlockStop(self.uc)

    def copy_memory(self, below: "Cpu", regions: Iterable[tuple[int, int]]) -> None:
        """Take what `below` holds in each `(start, size)` region that both map."""
        ram.copy(below.uc, self.uc, regions)

    def ctl_remove_cache(self, address: int, end: int) -> None:
        """Drop the translation of code that a write has replaced."""
        self.uc.ctl_remove_cache(address, end)

    def el3(self, midr: int | None = None) -> El3:
        """What the core keeps at EL3, for a run that starts there: `midr` is its MIDR."""
        # The self-tests a kernel needs run CPUs of their own: here, and not in the
        # hook that enters the kernel.
        kernel.self_test()
        return El3(self.uc, midr)

    def kernel32(
        self, tree: int, entry: int, *, attach: Attach, smc: Smc, wire: Wire
    ) -> kernel.Kernel32:
        """The 32-bit kernel whose zImage is at `entry`, and its device tree at `tree`.

        `attach` puts a model on the machine's registers, `wire` builds the board's
        devices, and `smc` answers the kernel's SMCs.
        """
        return kernel.Kernel32(self, tree, entry, attach, wire, smc)

    def kernel64(self, tree: int, entry: int, *, attach: Attach, wire: Wire) -> kernel.Kernel64:
        """Model what the 64-bit kernel at `entry` needs, as `kernel32` does.

        The machine runs it: in slices, with what is `EL3`'s in between.
        """
        return kernel.Kernel64(self, tree, entry, attach, wire)

    def map_missing(self, whom: str, when: Callable[[], bool]) -> None:
        """Map each page outside every mapping that `whom` reaches while `when` says so.

        It reads 0, and is reported once. At any other time the access ends the run.
        """
        self.uc.hook_add(
            unicorn.UC_HOOK_MEM_UNMAPPED,
            lambda uc, access, address, size, value, data: map_page(
                uc, access, address, size, self.read("pc"), whom, when()
            ),
        )

    def map_ram(self, start: int, size: int, below: "Cpu | None" = None) -> None:
        """Map DRAM, on the same memory as the CPU `below` when that maps the same DRAM."""
        self._check_free(start, size)
        ram.map_ram(self.uc, start, size, None if below is None else below.uc)

    def map_registers(self, registers: Registers) -> None:
        """Have `registers` answer each access in its range."""
        self._check_free(registers.start, registers.size)
        map_window(self.uc, registers)

    def map_rom(self, start: int, data: bytes) -> None:
        """Map `data`, with zeros up to a whole page, as memory that a write leaves as it is."""
        size = -(-len(data) // PAGE) * PAGE
        self._check_free(start, size)
        self.uc.mem_map(start, size, unicorn.UC_PROT_READ | unicorn.UC_PROT_EXEC)
        self.uc.mem_write(start, data)
        # True has the run go on, without the write.
        self.uc.hook_add(
            unicorn.UC_HOOK_MEM_WRITE_PROT,
            lambda uc, access, address, size, value, data: True,
            begin=start,
            end=start + size - 1,
        )

    def mem_map(self, start: int, size: int) -> None:
        self._check_free(start, size)
        self.uc.mem_map(start, size)

    def mem_read(self, address: int, size: int) -> bytearray:
        try:
            data: bytearray = self.uc.mem_read(address, size)
        except unicorn.UcError as e:
            raise Unmapped(str(e)) from None
        return data

    def mem_write(self, address: int, data: bytes) -> None:
        try:
            self.uc.mem_write(address, data)
        except unicorn.UcError as e:
            raise Unmapped(str(e)) from None

    def on_address(
        self, address: int, act: Callable[[int], object], end: int | None = None
    ) -> None:
        """Call `act` with the address each time execution reaches it, before it runs.

        With `end`, that is each address from `address` to `end`, inclusive. During a run,
        code that already ran calls it from the next run on.
        """
        self.hooked = True
        self.uc.hook_add(
            unicorn.UC_HOOK_CODE,
            lambda uc, at, size, data: act(at),
            begin=address,
            end=address if end is None else end,
        )

    def on_block(self, start: int, end: int, act: Callable[[int], object]) -> None:
        """Call `act` with the address of each block that starts in `start`-`end`, inclusive.

        As for `on_address`, code that already ran calls it from the next run on.
        """
        self.hooked = True
        self.uc.hook_add(
            unicorn.UC_HOOK_BLOCK, lambda uc, at, size, data: act(at), begin=start, end=end
        )

    def on_exception(self, act: Callable[[Trap], object]) -> None:
        """Call `act` with each exception, which the CPU does not take by itself."""
        self.uc.hook_add(unicorn.UC_HOOK_INTR, lambda uc, number, data: act(Trap(number)))

    def on_new_block(self, start: int, end: int, act: Callable[[int], object]) -> None:
        """Call `act` with each block that starts in `start`-`end`, before it first runs.

        Unicorn calls it as it translates a block, so a loop costs nothing after its first
        turn, and a block whose translation is dropped is new again. The first block the
        CPU ever runs is not reported.
        """

        def call(uc: unicorn.Uc, block: Any, last: Any, data: Any) -> None:
            act(block.pc)

        self.uc.hook_add(unicorn.UC_HOOK_EDGE_GENERATED, call, begin=start, end=end)

    def read(self, name: str) -> int:
        """The register `name`: `r0`, `x0`, `sp`, `lr`, `pc`, `cpsr`, `pstate`, `sctlr`."""
        value: int = (
            self.uc.reg_read(self.names[name])
            if name in self.names
            else self.uc.reg_read(self.system_reg, self._system(name))
        )
        return value

    def report(self) -> None:
        """Print what the probes kept, and what was skipped of the instructions Unicorn lacks."""
        self.probes.report()
        if self.wide_moves is not None:
            self.wide_moves.report()

    def report_unmapped(self) -> None:
        """Print an access outside every mapping, which ends the run."""
        self.probes.unmapped()

    def run(
        self,
        begin: int,
        until: int | None = None,
        *,
        at_block: bool = False,
        code: Iterable[tuple[int, int]] = (),
        count: int = 0,
        exits: Iterable[int] = (),
        seconds: float = 0,
        taken: int | None = None,
    ) -> emu.Outcome:
        """Run from `begin` to `until`, as `emu.run` does. A fault is an outcome like any other.

        With `at_block`, the end of `seconds` stops it where a block starts, and the
        outcome is `cut`: a caller that runs in slices goes on from its `resume`. `exits`
        are more addresses to stop at. Bit 0 of `begin` starts the run in Thumb.
        """
        emu.check_seconds(seconds)
        if self.hooked:
            self.uc.ctl_flush_tb()
            self.hooked = False
        until = self.nowhere if until is None else until
        stop = self.block_stop if at_block else None
        if stop is not None:
            stop.clear()
        try:
            request = None if stop is None else stop.request
            outcome = emu.run(
                self.uc,
                begin,
                until,
                seconds,
                count,
                code,
                request,
                exits,
                taken,
                self.searched,
            )
            # The stop can be asked for just as the run ends for another reason.
            cut = outcome.stopped and stop is not None and stop.asked_for
            outcome = outcome._replace(cut=cut)
        except (unicorn.UcError, Unmapped) as e:
            outcome = emu.Outcome(emu.End.FAULTED, self.read("pc"), f"UcError {e}")
        thumb = "cpsr" in self.names and self.read("cpsr") & THUMB
        outcome = outcome._replace(resume=outcome.pc | (1 if thumb else 0))
        self.note(outcome)
        return outcome

    def share_memory(self, other: "Cpu", region: tuple[int, int], sources: Iterable["Cpu"]) -> None:
        """Map `region` here and in `other`, which maps it already, on the same host memory.

        It holds what each of `sources` does there, each laid over the one before.
        """
        whole_pages(*region)
        block = ram.share([cpu.uc for cpu in sources], other.uc, self.uc, region)
        self.shared.append(block)
        other.shared.append(block)

    def stop(self) -> None:
        """End the run, from anything it calls."""
        self.uc.emu_stop()

    def write(self, name: str, value: int) -> None:
        if name in self.names:
            self.uc.reg_write(self.names[name], value)
        else:
            self.uc.reg_write(self.system_reg, (*self._system(name), value))


class Emulator:
    """What a machine is given: a maker of CPUs, with the probes a run asks for.

    `every` adds the probes of each CPU, and `first` those of the first one alone.
    """

    @property
    def faulted(self) -> bool:
        """Whether a fault ended the last run of any CPU."""
        return emu.End.FAULTED in self.ends

    @property
    def interrupted(self) -> bool:
        """Whether the user asked for the run to end."""
        return emu.INTERRUPTED.is_set()

    def __init__(
        self, every: AddProbes = lambda probes: None, first: AddProbes = lambda probes: None
    ) -> None:
        self.every, self.first = every, first
        self.started = False
        # What ended the last run of each CPU.
        self.ends: list[emu.End | None] = []

    def cpu(self, arch: str, *, features: Collection[str] = (), model: str | None = None) -> Cpu:
        """A CPU with nothing mapped: `arch` is `arm` or `arm64`."""
        number = len(self.ends)
        self.ends.append(None)

        def note(outcome: emu.Outcome) -> None:
            self.ends[number] = outcome.end

        cpu = Cpu(arch, model, features, note)
        self.every(cpu.probes)
        if not self.started:
            self.first(cpu.probes)
        self.started = True
        return cpu

    def deadline(self, seconds: float) -> emu.Deadline:
        """A budget of wall clock from now, to spend in slices. 0 is no limit."""
        return emu.Deadline(seconds)


class Unmapped(LookupError):
    """An access to memory the CPU does not map."""


def whole_pages(start: int, size: int) -> None:
    """Refuse a range that no page table could map, which Unicorn calls an invalid argument."""
    if size <= 0 or start % PAGE or size % PAGE:
        raise ValueError(f"{size:#x} bytes at {start:#x}: not whole pages of {PAGE:#x}")
