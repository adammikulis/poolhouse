"""vLLM and SGLang specs are served by their engine, through the same lease as llama-server."""

from __future__ import annotations

import sys

import pytest

from poolhouse import procscan
from poolhouse.serve import ServerManager, ServerSpec
from poolhouse.serve.backend import ServerFailed
from poolhouse.serve.ports import free_port
from poolhouse.serve.python_engines import ENGINES, SGLangBackend, VllmBackend

pytest_plugins = ["serve_node"]
pytestmark = pytest.mark.usefixtures("serve_leases")


def test_each_engine_builds_its_own_server_command(tmp_path):
    spec = ServerSpec(model=str(tmp_path), port=9001, context=8192, parallel=4, engine="vllm")
    vllm = VllmBackend().command(spec)
    assert vllm[:3] == [sys.executable, "-m", "vllm.entrypoints.openai.api_server"]
    assert vllm[vllm.index("--max-model-len") + 1] == "8192"
    assert vllm[vllm.index("--max-num-seqs") + 1] == "4"
    sglang = SGLangBackend().command(spec)
    assert sglang[:3] == [sys.executable, "-m", "sglang.launch_server"]
    assert sglang[sglang.index("--context-length") + 1] == "8192"


def test_the_manager_serves_a_spec_with_the_engine_it_names(tmp_path):
    manager = ServerManager(state_file=tmp_path / "servers.json")
    assert manager.backend_for(ServerSpec(context=4096, model="m", engine="sglang")) is ENGINES["sglang"]
    with pytest.raises(ServerFailed, match="no serving engine"):
        manager.backend_for(ServerSpec(context=4096, model="m", engine="nope"))


def test_an_engine_server_is_leased_recorded_and_released(tmp_path, monkeypatch):
    """A real process on a real port: a stand-in engine module that answers /health."""

    engine = tmp_path / "engine.py"
    engine.write_text(
        "import sys\n"
        "from http.server import BaseHTTPRequestHandler\n"
        "from poolhouse.http import Server\n"
        "class H(BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        self.send_response(200); self.end_headers(); self.wfile.write(b'{}')\n"
        "    def log_message(self, *a):\n"
        "        pass\n"
        "Server(('127.0.0.1', int(sys.argv[sys.argv.index('--port') + 1])), H).serve_forever()\n")
    monkeypatch.setattr(VllmBackend, "command",
                        lambda self, spec: [sys.executable, str(engine), "--port", str(spec.port)])
    manager = ServerManager(state_file=tmp_path / "servers.json")
    info = manager.broker.take(ServerSpec(context=4096, model="Qwen/Qwen3-0.6B", port=free_port(), engine="vllm"),
                         roam=False, timeout=30.0)
    try:
        assert info.backend == "vllm" and procscan.alive(info.pid)
        assert info.log_path.name.startswith(f"vllm-{info.port}-") and info.log_path.is_file()
    finally:
        manager.broker.drop(info)
    assert not procscan.alive(info.pid)
