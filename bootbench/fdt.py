"""A flattened device tree: how one is written, its nodes, and the change a run makes to it."""

import struct
from collections.abc import Iterator, Mapping
from typing import NamedTuple

# The tokens of the structure block. FDT_NOP is skipped.
BEGIN_NODE, END_NODE, PROP, NOP, END = 1, 2, 3, 4, 9
MAGIC = 0xD00DFEED
# The version `build` writes, and the oldest one it can be read as.
VERSION, READ_AS = 17, 16
# The size of the header, and of the empty list of reserved memory after it.
HEADER, RESERVED = 0x28, 0x10

# A node to write: its properties, as bytes, and the nodes in it.
type Contents = Mapping[str, bytes | Contents]


class Node(dict[str, bytes]):
    """A node's properties, by name."""

    def base(self, index: int = 0) -> int:
        """The address of the `reg` entry `index`: two cells of address, then two of size."""
        reg = self.cells("reg")
        return reg[4 * index] << 32 | reg[4 * index + 1]

    def cells(self, name: str) -> tuple[int, ...]:
        """The property `name`, as the 32-bit cells it holds."""
        value = self[name]
        return struct.unpack(f">{len(value) // 4}I", value)


class Token(NamedTuple):
    """One token of the structure block, and where its bytes begin and end in the tree."""

    kind: int
    begin: int
    end: int
    # A node's name or a property's.
    name: str = ""
    value: bytes = b""


class Tree(dict[str, Node]):
    """A device tree's nodes, by path, in the tree's order."""

    def first(self, text: bytes) -> Node | None:
        """The first node whose `compatible` holds `text`, or None."""
        return next(iter(self.matching(text)), None)

    def matching(self, text: bytes, enabled: bool = False) -> list[Node]:
        """Each node whose `compatible` holds `text`.

        With `enabled`, a node whose `status` says disabled is left out.
        """
        return [
            node
            for node in self.values()
            if text in node.get("compatible", b"")
            and not (enabled and node.get("status") == b"disabled\0")
        ]


def _padded(data: bytes) -> bytes:
    return data + bytes(-len(data) % 4)


def _tokens(blob: bytes) -> Iterator[Token]:
    """Each token of a tree but its FDT_NOPs, as far as its FDT_END."""
    _, _, at, off_strings = struct.unpack_from(">IIII", blob, 0)
    strings = blob[off_strings:]
    while True:
        (kind,) = struct.unpack_from(">I", blob, at)
        token = Token(kind, at, at + 4)
        if kind == END:
            return
        if kind == BEGIN_NODE:
            end = blob.index(b"\0", at + 4)
            token = Token(kind, at, (end + 4) & ~3, blob[at + 4 : end].decode())
        elif kind == PROP:
            length, name = struct.unpack_from(">II", blob, at + 4)
            value = blob[at + 12 : at + 12 + length]
            key = strings[name : strings.index(b"\0", name)].decode()
            token = Token(kind, at, (at + 12 + length + 3) & ~3, key, value)
        if kind != NOP:
            yield token
        at = token.end


def build(root: Contents) -> bytes:
    """The flattened device tree of `root`."""
    structure, strings = bytearray(), bytearray()

    def add(name: str, node: Contents) -> None:
        structure.extend(cells(BEGIN_NODE) + _padded(text(name)))
        # A node's properties come before the nodes in it.
        for key, value in node.items():
            if isinstance(value, bytes):
                structure.extend(cells(PROP, len(value), len(strings)) + _padded(value))
                strings.extend(text(key))
        for key, value in node.items():
            if not isinstance(value, bytes):
                add(key, value)
        structure.extend(cells(END_NODE))

    add("", root)
    structure.extend(cells(END))
    at = HEADER + RESERVED
    end = at + len(structure)
    offsets = (end + len(strings), at, end, HEADER)
    header = cells(MAGIC, *offsets, VERSION, READ_AS, 0, len(strings), len(structure))
    return header + bytes(RESERVED) + structure + strings


def cells(*values: int) -> bytes:
    """A property's value of 32-bit cells."""
    return struct.pack(f">{len(values)}I", *values)


def nodes(blob: bytes) -> Tree:
    """The nodes of a flattened device tree."""
    path: list[str] = []
    found = Tree()
    for token in _tokens(blob):
        if token.kind == BEGIN_NODE:
            path.append(token.name)
            found["/".join(path)] = Node()
        elif token.kind == END_NODE:
            path.pop()
        elif token.kind == PROP:
            found["/".join(path)][token.name] = token.value
    return found


def one_core(blob: bytes) -> bytes:
    """The tree with every CPU but the first made FDT_NOP, so the kernel sees one core.

    Unicorn runs one core. A kernel told of four powers the others on through
    PSCI, waits for each to come online, and keeps trying as its load changes.
    Tokens become NOPs in place, so the tree keeps its size.
    """
    path: list[Token] = []
    # The first byte of each CPU's node, in the tree's order.
    cpus: list[int] = []
    out = bytearray(blob)
    for token in _tokens(blob):
        if token.kind == BEGIN_NODE:
            path.append(token)
        elif token.kind == PROP:
            is_cpu = token.name == "device_type" and token.value == b"cpu\0"
            if is_cpu and [node.name for node in path[:2]] == ["", "cpus"]:
                cpus.append(path[-1].begin)
        elif token.kind == END_NODE and (begin := path.pop().begin) in cpus[1:]:
            out[begin : token.end] = struct.pack(">I", NOP) * ((token.end - begin) // 4)
    return bytes(out)


def text(value: str) -> bytes:
    """A property's value of one string."""
    return value.encode() + b"\0"
