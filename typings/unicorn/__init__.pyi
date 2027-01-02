"""The part of Unicorn that bootbench uses, since its own annotations leave types out."""

from collections.abc import Callable, Iterator, Sequence
from typing import Any

UC_ARCH_ARM: int
UC_ARCH_ARM64: int
UC_HOOK_BLOCK: int
UC_HOOK_CODE: int
UC_HOOK_EDGE_GENERATED: int
UC_HOOK_INSN: int
UC_HOOK_INSN_INVALID: int
UC_HOOK_INTR: int
UC_HOOK_MEM_READ: int
UC_HOOK_MEM_UNMAPPED: int
UC_HOOK_MEM_WRITE: int
UC_HOOK_MEM_WRITE_PROT: int
UC_MEM_FETCH_UNMAPPED: int
UC_MODE_ARM: int
UC_PROT_ALL: int
UC_PROT_EXEC: int
UC_PROT_READ: int

# What each kind of hook calls, by what it is given.
type _OnBlock = Callable[[Uc, int, int, Any], object]
type _OnException = Callable[[Uc, int, Any], object]
type _OnInstruction = Callable[[Uc, int, Any, Any], object]
type _OnInvalid = Callable[[Uc, Any], object]
type _OnMemory = Callable[[Uc, int, int, int, int, Any], object]

class _UcContext:
    context: Any

    def __bytes__(self) -> bytes: ...

class Uc:
    _uch: Any

    def __init__(self, arch: int, mode: int, cpu: int | None = None) -> None: ...
    def context_restore(self, context: _UcContext) -> None: ...
    def context_save(self) -> _UcContext: ...
    def ctl_exits_enabled(self, enable: bool) -> None: ...
    def ctl_flush_tb(self) -> None: ...
    def ctl_get_arch(self) -> int: ...
    def ctl_get_exits(self) -> Sequence[int]: ...
    def ctl_remove_cache(self, lbound: int, ubound: int) -> None: ...
    def ctl_set_cpu_model(self, model: int) -> None: ...
    def ctl_set_exits(self, exits: Sequence[int]) -> None: ...
    def emu_start(self, begin: int, until: int, timeout: int = 0, count: int = 0) -> None: ...
    def emu_stop(self) -> None: ...
    def hook_add(
        self,
        htype: int,
        callback: _OnBlock | _OnException | _OnInstruction | _OnInvalid | _OnMemory,
        user_data: Any = None,
        begin: int = 1,
        end: int = 0,
        aux1: int = 0,
        aux2: int = 0,
    ) -> int: ...
    def hook_del(self, handle: int) -> None: ...
    def mem_map(self, address: int, size: int, perms: int = ...) -> None: ...
    def mem_map_ptr(self, address: int, size: int, perms: int, ptr: int) -> None: ...
    def mem_read(self, address: int, size: int) -> bytearray: ...
    def mem_regions(self) -> Iterator[tuple[int, int, int]]: ...
    def mem_unmap(self, address: int, size: int) -> None: ...
    def mem_write(self, address: int, data: bytes) -> None: ...
    def mmio_map(
        self,
        address: int,
        size: int,
        read_cb: Callable[[Uc, int, int, Any], int] | None,
        read_ud: Any,
        write_cb: Callable[[Uc, int, int, int, Any], None] | None,
        write_ud: Any,
    ) -> None: ...
    # An `int` for every register but the vector and coprocessor ones, whose value is a tuple.
    def reg_read(self, reg_id: int, aux: Any = None) -> Any: ...
    def reg_write(self, reg_id: int, value: Any) -> None: ...

class UcError(Exception):
    errno: int
