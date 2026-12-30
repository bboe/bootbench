import struct

import pytest
import unicorn.arm_const as A
from programs import Words, make_cpu

from bootbench.emulator import Cpu
from bootbench.probes import Probes
from bootbench.window import map_window

MMIO = 0x10000000


@pytest.fixture
def run(capsys):
    """Run ARM code with r1 at a register and `lr` at 0x99, once `ask` has added its probes."""

    def run(ask, *words, r1=MMIO + 4):
        uc = make_cpu(*words)
        uc.reg_write(A.UC_ARM_REG_R1, r1)
        uc.reg_write(A.UC_ARM_REG_LR, 0x99)
        probes = Probes(uc)
        ask(probes)
        map_window(uc, Words(MMIO, 0x1000))
        uc.emu_start(0x1000, 0x1000 + 4 * len(words))
        probes.report()
        return uc, capsys.readouterr().out.splitlines()

    return run


def test_peek_prints_the_arguments_of_a_call(run):
    _, out = run(lambda probes: probes.peek(0x1004), 0xE3A00005, 0xE1A00000)  # mov r0, #5; nop
    assert out == ["PEEK| 0x1004 lr=0x99 0x5 0x10000004 0x0 0x0 0x0 0x0"]


@pytest.mark.parametrize("at", [MMIO + 4, 0x1800])
def test_reads_prints_the_first_three_of_each_address(at, run):
    # Four times: ldr r0, [r1]
    _, out = run(lambda probes: probes.reads(at, at + 3), *[0xE5910000] * 4, r1=at)
    assert out == [f"READ| {at:#x} from pc={0x1000 + 4 * n:#x} lr=0x99" for n in range(3)]


def test_stub_returns_its_value_in_64_bit_code(capsys):
    # bl 0x1010; mov x5, x0; b 0x1018; nop; the function: mov x0, #1; ret
    cpu = Cpu("arm64")
    cpu.mem_map(0x1000, 0x1000)
    code = (0x94000004, 0xAA0003E5, 0x14000004, 0xD503201F, 0xD2800020, 0xD65F03C0)
    cpu.mem_write(0x1000, struct.pack("<6I", *code))
    cpu.probes.stub(0x1010, 7)
    assert cpu.run(0x1000, 0x1018).reached
    assert cpu.read("x5") == 7


def test_stub_returns_its_value_to_the_caller(run):
    # bl 0x100c; mov r5, r0; b 0x1010; the function: mov r0, #1
    words = (0xEB000001, 0xE1A05000, 0xEA000000, 0xE3A00001)
    uc, out = run(lambda probes: probes.stub(0x100C, 7), *words)
    assert uc.reg_read(A.UC_ARM_REG_R5) == 7
    assert out == ["stub: 0x100c returns 0x7"]


def test_trace_keeps_the_last_pcs(run):
    _, out = run(lambda probes: probes.trace_last(2), *[0xE1A00000] * 4)
    assert out == ["trace: 0x1008 0x100c"]


def test_watch_counts_hits_and_says_when_there_were_none(run):
    def ask(probes):
        probes.watch(0x1004)
        probes.watch(0x2000)

    _, out = run(ask, 0xE1A00000, 0xE1A00000)
    assert out == ["hits 0x1004 1", "hits 0x2000 0"]


@pytest.mark.parametrize("at", [MMIO + 4, 0x1800])
def test_wrote_prints_a_write_to_a_register_or_in_memory(at, run):
    # nop; mov r0, #5; str r0, [r1]
    words = (0xE1A00000, 0xE3A00005, 0xE5810000)
    _, out = run(lambda probes: probes.wrote(at, at + 3), *words, r1=at)
    assert out == [f"WROTE| 0x5 to {at:#x} from pc=0x1008"]
