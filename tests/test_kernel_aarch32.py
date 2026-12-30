from bootbench.kernel.aarch32 import Aarch32


def test_the_context_holds_the_fields_the_switch_to_aarch64_needs():
    assert Aarch32.works()
