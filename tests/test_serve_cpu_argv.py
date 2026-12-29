"""What llama-server is told when a server computes on the CPU."""

from __future__ import annotations

import pytest

from poolhouse.serve.backend import LlamaServerBackend, ServerSpec
from poolhouse.testing.canned import canned_binary


@pytest.mark.parametrize("settings", [{"device": "cpu"}, {"n_gpu_layers": 0}], ids=["device", "layers"])
def test_a_cpu_server_is_told_to_use_no_gpu_at_all(tmp_path, settings):
    backend = LlamaServerBackend(binary=canned_binary(tmp_path))
    argv = backend.command(ServerSpec(model="m.gguf", **settings))
    assert argv[argv.index("-ngl") + 1] == "0"
    # with no layers offloaded llama-server still takes card memory for buffers and host operations
    assert "--device" in argv and argv[argv.index("--device") + 1] == "none"
    assert "--no-op-offload" in argv
    assert backend.checked(argv), "the stand-in build lists every flag a spec can put on the line"


def test_a_gpu_server_keeps_its_devices(tmp_path):
    argv = LlamaServerBackend(binary=canned_binary(tmp_path)).command(ServerSpec(model="m.gguf"))
    assert "--device" not in argv and "--no-op-offload" not in argv
