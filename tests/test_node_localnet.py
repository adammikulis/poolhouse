"""The node's words for a dial macOS refuses, and the addresses its permission check sends to (Rust unit tests)."""
import pytest
from native_cargo import native_node_units, native_targets_built  # noqa: F401 (fixtures)

import testunits

NATIVE_TARGETS = (testunits.LIB,)


@pytest.mark.timeout(120, func_only=True)
@pytest.mark.parametrize("case", ["localnet", "probe", "reach"])
def test_native_local_network(native_targets_built, case):  # noqa: F811
    native_targets_built.run(case)
