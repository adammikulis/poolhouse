"""The node library's shard tests, run with the node itself under a Seatbelt sandbox, as a node started from a boxed agent's run is: macOS
starts no setuid program there, `/bin/ps` among them, and what a shard's run left must still be seen and ended."""

import sys
import time

import pytest
import testunits
from native_cargo import RUN_S, native_node_units, native_targets_built  # noqa: F401

from poolhouse.sandbox import seatbelt

NATIVE_TARGETS = (testunits.LIB,)


@pytest.mark.slow
@pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt is macOS's sandbox")
@pytest.mark.timeout(600, func_only=True)
def test_a_node_under_a_sandbox_still_sees_and_ends_what_its_shards_left(native_targets_built):  # noqa: F811
    units = native_targets_built
    package = units.staged / "poolhouse-node"
    argv = [seatbelt.BINARY, "-p", "(version 1)(allow default)", str(units.built[testunits.LIB]), "shard::", "--test-threads=1"]
    code, stdout, stderr = units.launch(argv, package, {**units.environment, "CARGO_MANIFEST_DIR": str(package)}, time.monotonic() + RUN_S)
    assert code == 0, stdout + stderr
    assert "shard::proc::tests::" in stdout and "shard::host::custody_tests::" in stdout, stdout
