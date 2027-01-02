import struct

import pytest
import unicorn

from bootbench.emulator import Cpu, Emulator, Unmapped

AT = 0x1000


class Device:
    """Four words of registers that note each access."""

    start, size = 0x10000000, 0x1000

    def __init__(self):
        self.seen = []

    def read(self, offset, size):
        self.seen.append(("read", offset, size))
        return 0x55

    def write(self, offset, size, value):
        self.seen.append(("write", offset, size, value))


def load(cpu, *words):
    cpu.mem_map(AT, 0x1000)
    cpu.mem_write(AT, struct.pack(f"<{len(words)}I", *words))


def make_cpu(*words, arch="arm", **more):
    cpu = Cpu(arch, **more)
    load(cpu, *words)
    return cpu


def test_a_call_added_after_a_run_is_made():
    cpu = make_cpu(0xE2800001, 0xE2822001, 0xEAFFFFFC)  # add r0, r0, #1; add r2, r2, #1; b back
    cpu.run(AT, seconds=0.02)
    seen = []
    cpu.on_address(AT + 4, seen.append)
    cpu.on_block(AT, AT, seen.append)
    cpu.run(AT, count=2)
    assert seen == [AT, AT + 4]


def test_a_cpu_feature_that_is_not_known_is_refused():
    with pytest.raises(ValueError, match="no CPU feature x87"):
        Cpu("arm", features=["x87"])


def test_a_cpu_goes_to_the_registers_it_maps():
    device = Device()
    cpu = make_cpu(0xE5901004, 0xE5C01008)  # ldr r1, [r0, #4]; strb r1, [r0, #8]
    cpu.map_registers(device)
    cpu.write("r0", device.start)
    assert cpu.run(AT, AT + 8).reached
    assert cpu.read("r1") == 0x55
    assert device.seen == [("read", 4, 4), ("write", 8, 1, 0x55)]


@pytest.mark.parametrize(
    ("arch", "word", "register", "part"),
    [("arm", 0xEE100F10, "r0", 0xC07), ("arm64", 0xD5380000, "x0", 0xD07)],  # reads of MIDR
)
def test_a_cpu_is_a_cortex_a7_or_a57_unless_a_model_is_named(arch, word, register, part):
    cpu = make_cpu(word, arch=arch)
    assert cpu.run(AT, AT + 4).reached
    assert cpu.read(register) >> 4 & 0xFFF == part


def test_a_fault_is_an_outcome():
    cpu = make_cpu(0xE5901000)  # ldr r1, [r0]
    outcome = cpu.run(AT, AT + 4)
    assert not outcome.reached
    assert str(outcome).startswith("UcError ")


def test_a_fault_of_any_cpu_is_kept_until_it_runs_again():
    emulator = Emulator()
    first, second = emulator.cpu("arm"), emulator.cpu("arm")
    load(second, 0xE320F000)  # nop
    first.run(AT)
    second.run(AT, AT + 4)
    assert emulator.faulted
    load(first, 0xE320F000)
    first.run(AT, AT + 4)
    assert not emulator.faulted


def test_a_machine_that_reaches_past_memory_ends_the_run():
    cpu = make_cpu(0xE320F000)  # nop
    cpu.on_address(AT, lambda address: cpu.mem_read(0x80000000, 4))
    assert str(cpu.run(AT, AT + 4)).startswith("UcError ")


def test_a_new_block_is_told_of_once_before_it_runs():
    # mov r1, #3; loop: subs r1, r1, #1; bne loop; mov r0, #1; b .
    cpu = make_cpu(0xE3A01003, 0xE2511001, 0x1AFFFFFD, 0xE3A00001, 0xEAFFFFFE)
    loop, after = AT + 4, AT + 12
    seen = []

    def act(address):
        seen.append((address, cpu.read("r0")))
        if address == after:
            cpu.stop()

    cpu.on_new_block(AT, after, act)
    assert cpu.run(AT, seconds=5).pc == after
    assert seen == [(loop, 0), (after, 0)]
    cpu.run(AT, seconds=0.02)
    assert len(seen) == 2
    cpu.ctl_remove_cache(AT, after + 4)
    assert cpu.run(AT, seconds=5).pc == after
    assert seen[2:] == [(AT, 1), (loop, 1), (after, 1)]


def test_a_page_beside_the_registers_can_be_missing():
    cpu, device = make_cpu(0xE5901000), Device()  # ldr r1, [r0]
    cpu.map_registers(device)
    cpu.map_missing("the test", lambda: True)
    cpu.write("r0", device.start + device.size)
    cpu.write("r1", 5)
    assert cpu.run(AT, AT + 4).reached
    assert cpu.read("r1") == 0


def test_a_probe_shows_an_access_before_the_registers_answer(capsys):
    def ask(probes):
        probes.reads(Device.start, Device.start + 7)
        probes.wrote(Device.start + 8, Device.start + 11)

    cpu = Emulator(ask).cpu("arm")
    load(cpu, 0xE5901004, 0xE5801008)  # ldr r1, [r0, #4]; str r1, [r0, #8]
    cpu.map_registers(Device())
    cpu.write("r0", Device.start)
    cpu.run(AT, AT + 8)
    assert [line.split(" from")[0] for line in capsys.readouterr().out.splitlines()] == [
        "READ| 0x10000004",
        "WROTE| 0x55 to 0x10000008",
    ]


def test_a_register_that_nothing_answers_reads_0():
    cpu, device = make_cpu(0xE5901000), Device()  # ldr r1, [r0]
    device.read = lambda offset, size: None
    cpu.map_registers(device)
    cpu.write("r0", device.start)
    cpu.write("r1", 5)
    assert cpu.run(AT, AT + 4).reached
    assert cpu.read("r1") == 0


def test_a_run_in_slices_goes_on_from_where_a_block_starts():
    # loop: add r0, r0, #1; cmp r0, r1; bne loop
    cpu = make_cpu(0xE2800001, 0xE1500001, 0x1AFFFFFC)
    cpu.write("r1", 0x4000000)
    begin, cuts = AT, 0
    while (outcome := cpu.run(begin, AT + 12, at_block=True, seconds=0.02)).cut:
        assert (begin := cpu.read("pc")) == AT
        cuts += 1
    assert outcome.reached
    assert cuts
    assert cpu.read("r0") == 0x4000000


def test_a_run_of_64_bit_code_ends_at_a_branch_to_itself():
    cpu = make_cpu(0xD2800020, 0x14000000, arch="arm64")  # mov x0, #1; b .
    assert str(cpu.run(AT, code=[(AT, 8)])) == "parked at 0x1004: a branch to itself"
    assert cpu.read("x0") == 1


@pytest.mark.parametrize("stop", [{"count": 3}, {"at_block": True, "seconds": 0.02}])
def test_a_run_of_thumb_code_goes_on_from_its_resume(stop):
    cpu = Cpu("arm")
    cpu.mem_map(AT, 0x1000)
    cpu.mem_write(AT, struct.pack("<2H", 0x3001, 0xE7FD))  # loop: adds r0, #1; b loop
    outcome = cpu.run(AT | 1, **stop)
    before = cpu.read("r0")
    # On a busy computer a slice can end before its first block.
    for _ in range(100):
        assert outcome.stopped
        assert outcome.resume == outcome.pc | 1
        outcome = cpu.run(outcome.resume, **stop)
        if cpu.read("r0") > before:
            break
    assert cpu.read("r0") > before


def test_a_run_that_reaches_its_end_as_the_stop_comes_is_not_cut():
    cpu = make_cpu(0xE2800001)  # add r0, r0, #1
    cpu.uc.hook_add(unicorn.UC_HOOK_CODE, lambda *_: cpu.block_stop.request())
    outcome = cpu.run(AT, AT + 4, at_block=True)
    assert outcome.reached
    assert not outcome.cut


def test_a_shared_region_holds_what_its_sources_did():
    region, second_page = (AT, 0x2000), AT + 0x1000
    first, second, other, cpu = (Cpu("arm") for _ in range(4))
    for each in (first, other):
        each.mem_map(*region)
        each.mem_write(AT, b"lost")
    first.mem_write(second_page, b"1st.")
    second.mem_map(AT, 0x1000)
    second.mem_write(AT, b"2nd.")
    cpu.share_memory(other, region, [first, second])
    for each in (cpu, other):
        assert each.mem_read(AT, 4) == b"2nd."
        assert each.mem_read(second_page, 4) == b"1st."
    cpu.mem_write(AT, b"both")
    assert other.mem_read(AT, 4) == b"both"


def test_an_access_to_memory_that_is_not_there_is_a_lookup_error():
    cpu = Cpu("arm")
    with pytest.raises(Unmapped):
        cpu.mem_read(0x5000, 4)
    with pytest.raises(LookupError):
        cpu.mem_write(0x5000, b"word")


def test_an_exception_and_a_block_are_told_of():
    cpu = make_cpu(0xD4000003, 0x14000001, 0, arch="arm64")  # smc #0; b .+4; udf #0
    seen = []

    def on_exception(trap):
        seen.append((trap.smc, trap.undefined))
        if trap.undefined:
            cpu.stop()

    cpu.on_exception(on_exception)
    cpu.on_block(AT + 8, AT + 0xFFF, seen.append)
    cpu.run(AT, seconds=5)
    assert seen == [(True, False), AT + 8, (False, True)]


def test_memory_carries_over_to_the_next_cpu():
    below = make_cpu(0x12345678)
    cpu = make_cpu()
    cpu.copy_memory(below, [(AT, 0x1000)])
    assert cpu.mem_read(AT, 4) == below.mem_read(AT, 4)


def test_on_address_can_send_the_cpu_elsewhere():
    cpu = make_cpu(0xE3A00001, 0xE3A00002, 0xE3A01003)  # mov r0, #1; mov r0, #2; mov r1, #3
    cpu.on_address(AT + 4, lambda address: cpu.write("pc", address + 4))
    cpu.run(AT, AT + 12)
    assert (cpu.read("r0"), cpu.read("r1")) == (1, 3)


def test_only_the_first_cpu_gets_what_is_asked_for_it():
    every, first = [], []
    emulator = Emulator(every.append, first.append)
    cpus = [emulator.cpu("arm"), emulator.cpu("arm64", model="max")]
    assert every == [cpu.probes for cpu in cpus]
    assert first == [cpus[0].probes]


def test_registers_go_by_name():
    cpu = Cpu("arm64")
    for n, name in enumerate(("x0", "x28", "x29", "x30", "sp")):
        cpu.write(name, n + 1)
    assert [cpu.read(name) for name in ("x0", "x28", "x29", "x30", "sp")] == [1, 2, 3, 4, 5]


def test_registers_of_the_system_go_by_name():
    cpu = Cpu("arm", model="cortex-a7")
    cpu.write("ttbr0", 0x40000000)
    assert cpu.read("ttbr0") == 0x40000000
    assert cpu.read("sctlr") & 1 == 0  # no MMU yet


def test_rom_keeps_its_bytes():
    # ldr r1, [r0]; str r2, [r0]; ldr r3, [r0]
    cpu = make_cpu(0xE5901000, 0xE5802000, 0xE5903000)
    cpu.map_rom(0x8000, b"mask")
    cpu.write("r0", 0x8000)
    assert cpu.run(AT, AT + 12).reached
    assert cpu.read("r1") == cpu.read("r3") == int.from_bytes(b"mask", "little")


def test_rom_runs():
    cpu = Cpu("arm")
    cpu.map_rom(AT, struct.pack("<I", 0xE3A00005))  # mov r0, #5
    assert cpu.run(AT, AT + 4).reached
    assert cpu.read("r0") == 5


@pytest.mark.parametrize(
    ("ask", "said"),
    [
        (lambda: Cpu("mips"), "no architecture mips: arm or arm64"),
        (lambda: Cpu("arm", "cortex-m4"), "no arm model cortex-m4: cortex-a7"),
        (lambda: Cpu("arm").read("x0"), "no register x0: r0, "),
        (lambda: Cpu("arm").write("x0", 1), "no register x0: r0, "),
        (lambda: Cpu("arm").mem_map(AT + 1, 0x1000), "0x1000 bytes at 0x1001: not whole pages"),
        (lambda: Cpu("arm").map_ram(AT, 0x10), "0x10 bytes at 0x1000: not whole pages"),
        (lambda: Cpu("arm").share_memory(Cpu("arm"), (AT, 0x800), []), "not whole pages"),
        (lambda: make_cpu().map_ram(0, 0x2000), "0x2000 bytes at 0x0: 0x1000-0x1fff is mapped"),
        (lambda: Cpu("arm", features=["el1"]), "no CPU feature el1 for arm: gicv3, "),
        (lambda: Cpu("arm64", features=["rmr"]), "no CPU feature rmr for arm64: el1"),
        (lambda: make_cpu().run(AT, seconds=-1), "seconds"),
    ],
)
def test_what_cannot_be_is_refused_by_name(ask, said):
    with pytest.raises(ValueError, match=said):
        ask()
