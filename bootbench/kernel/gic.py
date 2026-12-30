"""A GICv2, as far as a kernel on one core uses it.

Every interrupt has the same priority, so the GIC signals nothing while one is
active. Software-generated interrupts, which one core sends another, are not
modeled.
"""

# Each of the two register blocks is this large.
SIZE = 0x1000
# The distributor's set- and clear-enable banks, and its CPU targets.
ISENABLER, ICENABLER, ITARGETSR = 0x100, 0x180, 0x800
ENABLE_BANK, BANKED_TARGETS = 0x80, 0x20
# The CPU interface's acknowledge and end-of-interrupt registers, and the ID that
# an acknowledge reads when nothing is pending.
IAR, EOIR, SPURIOUS = 0xC, 0x10, 1023
IRQ_ID = 0x3FF
# The first PPI's and SPI's interrupt IDs.
PPI_BASE, SPI_BASE = 16, 32


class CpuInterface:
    """The registers a kernel takes and ends an interrupt through."""

    def __init__(self, gic: "Gic") -> None:
        self.gic = gic

    def read(self, offset: int, size: int) -> int | None:
        return self.gic.acknowledge() if offset == IAR else None

    def write(self, offset: int, size: int, value: int) -> None:
        if offset == EOIR:
            self.gic.end(value & IRQ_ID)


class Distributor:
    """The registers a kernel enables interrupts through."""

    def __init__(self, gic: "Gic") -> None:
        self.gic = gic

    def read(self, offset: int, size: int) -> int | None:
        if ITARGETSR <= offset < ITARGETSR + BANKED_TARGETS:
            # The banked targets of SGIs and PPIs read as this CPU, CPU 0.
            return int.from_bytes(bytes([1] * size), "little")
        for bank in (ISENABLER, ICENABLER):
            if bank <= offset < bank + ENABLE_BANK:
                # Both banks read as what is enabled. A kernel that masks every
                # IRQ before deep idle saves them from here, and sets them again.
                first = (offset - bank) * 8
                return sum(1 << n for n in range(8 * size) if first + n in self.gic.enabled)
        return None

    def write(self, offset: int, size: int, value: int) -> None:
        for bank in (ISENABLER, ICENABLER):
            if bank <= offset < bank + ENABLE_BANK:
                first = (offset - bank) * 8
                irqs = {first + n for n in range(32) if value >> n & 1}
                if bank == ISENABLER:
                    self.gic.enabled |= irqs
                else:
                    self.gic.enabled -= irqs


class Gic:
    """Which interrupts, by ID, are enabled, held high, pending and active."""

    def __init__(self) -> None:
        self.enabled: set[int] = set()
        # The level-triggered SPIs a device model holds high.
        self.lines: set[int] = set()
        # In the order the kernel takes them.
        self.pending: list[int] = []
        # Acknowledged, and not ended yet.
        self.active: list[int] = []
        self.distributor = Distributor(self)
        self.cpu_interface = CpuInterface(self)

    def acknowledge(self) -> int:
        """Make the first interrupt that waits active, and return it."""
        if not (waiting := self.waiting()):
            return SPURIOUS
        irq = waiting[0]
        self.pending.remove(irq)
        self.active.append(irq)
        return irq

    def drive(self, irq: int, level: bool) -> None:
        """Hold the level-triggered `irq` high, or let it go."""
        if level:
            self.lines.add(irq)
        else:
            self.lines.discard(irq)
            if irq in self.pending:
                self.pending.remove(irq)

    def end(self, irq: int) -> None:
        if irq in self.active:
            self.active.remove(irq)

    def latch(self) -> None:
        """Make each enabled line held high pending, unless it is pending or active."""
        self.pending += sorted(self.lines & self.enabled - set(self.pending) - set(self.active))

    def pend(self, irq: int) -> None:
        """Make `irq` pending, when it is enabled."""
        if irq in self.enabled and irq not in self.pending:
            self.pending.append(irq)

    def signals(self) -> bool:
        """Whether the core sees an IRQ."""
        return bool(self.waiting()) and not self.active

    def waiting(self) -> list[int]:
        """What is pending and enabled, in the order the kernel takes it."""
        return [irq for irq in self.pending if irq in self.enabled]
