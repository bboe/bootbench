import struct

import pytest

from bootbench import fdt

CPU = {"device_type": b"cpu\0", "l2": {"level": b"\0\0\0\2"}, "reg": b"\0\0\0\0"}


TREE = {
    "cpus": {"cpu@0": CPU, "cpu@1": CPU, "cpu@2": CPU, "map": {"kind": b"x"}},
    "serial@0": {"compatible": b"a,uart\0", "status": b"disabled\0"},
    "serial@1": {"compatible": b"b,uart\0a,uart\0"},
    "timer": {"device_type": b"cpu\0"},
}


@pytest.fixture
def blob():
    return make_tree(TREE)


def make_tree(root):
    """A flattened device tree of nested dicts: a bytes value is a property."""
    strings, body = bytearray(), bytearray()

    def pad():
        body.extend(bytes(-len(body) % 4))

    def add(name, node):
        body.extend(struct.pack(">I", fdt.BEGIN_NODE) + name.encode() + b"\0")
        pad()
        for key, value in node.items():
            if isinstance(value, dict):
                add(key, value)
                continue
            body.extend(struct.pack(">III", fdt.PROP, len(value), len(strings)) + value)
            pad()
            strings.extend(key.encode() + b"\0")
        body.extend(struct.pack(">II", fdt.NOP, fdt.END_NODE))

    add("", root)
    body.extend(struct.pack(">I", fdt.END))
    header = struct.pack(">IIII", 0xD00DFEED, 0, 40, 40 + len(body)).ljust(40, b"\0")
    return header + bytes(body + strings)


def test_base_reads_two_cells_of_a_reg_entry():
    node = fdt.Node(reg=struct.pack(">8I", 0, 0x1000, 0, 0x100, 1, 0x2000, 0, 0x100))
    assert (node.base(), node.base(1)) == (0x1000, 0x1_0000_2000)


def test_matching_finds_nodes_by_compatible(blob):
    nodes = fdt.nodes(blob)
    disabled, enabled = nodes["/serial@0"], nodes["/serial@1"]
    assert nodes.matching(b"a,uart\0") == [disabled, enabled]
    assert nodes.matching(b"a,uart\0", enabled=True) == [enabled]
    assert nodes.first(b"b,uart") is enabled
    assert nodes.first(b"gic") is None


def test_nodes_gives_each_by_path(blob):
    nodes = fdt.nodes(blob)
    assert nodes["/cpus/cpu@1"] == {"device_type": b"cpu\0", "reg": bytes(4)}
    assert nodes["/cpus/cpu@1/l2"] == {"level": b"\0\0\0\2"}


def test_one_core_leaves_the_first_cpu_and_the_rest_of_the_tree(blob):
    cut = fdt.one_core(blob)
    assert len(cut) == len(blob)
    before, after = fdt.nodes(blob), fdt.nodes(cut)
    gone = {f"/cpus/cpu@{n}{sub}" for n in (1, 2) for sub in ("", "/l2")}
    assert before.keys() - after.keys() == gone
    assert after == {path: node for path, node in before.items() if path not in gone}
