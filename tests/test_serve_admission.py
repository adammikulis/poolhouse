"""A server starts when the servers up and this one fit the memory this machine allows, which the node's lease table holds.

The backends here start a real child process per server and put a real HTTP server on the
port, so the registry records live pids, `release` stops a real process, and a leaked server
is a process that is still there. The lease table is a real node's.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from model_pins import pinned

from poolhouse import leasetable, limits, procscan, sentinel
from poolhouse.client import reported_models, serving_params
from poolhouse.ownership import recorded_servers
from poolhouse.serve import admission
from poolhouse.serve.backend import LlamaServerBackend, ServerBackend, ServerInfo, ServerSpec
from poolhouse.serve.manager import ServerManager
from poolhouse.serve.ports import free_port
from poolhouse.testing.canned import CANNED_MODEL_ID, Canned, CannedServer, canned_binary
from poolhouse.testing.registry import record_server
from poolhouse.ui.verdict import THRESHOLDS

pytest_plugins = ["serve_node"]
pytestmark = pytest.mark.usefixtures("serve_leases")

GIB = 1024 ** 3
SRC = str(Path(__file__).resolve().parent.parent / "src")


class ServedBackend(ServerBackend):
    """Starts a child process and a canned llama-server look-alike on the port asked for."""

    name = "fake"

    def __init__(self) -> None:
        self.started: list[ServerSpec] = []
        self.fakes: list[CannedServer] = []
        self.processes: list[subprocess.Popen] = []

    def command(self, spec: ServerSpec) -> list[str]:
        return ["sleep", "120"]

    def start(self, spec: ServerSpec, *, lease, timeout: float = 300.0, **starting) -> ServerInfo:
        self.started.append(spec)
        process = subprocess.Popen(["sleep", "120"])
        self.processes.append(process)
        slots = max(1, int(spec.parallel or 1))
        self.fakes.append(CannedServer(Canned(
            served_path=Path(str(spec.model)).name, context=int(spec.context), slots=slots),
            port=spec.port))
        return ServerInfo(base_url=f"http://127.0.0.1:{spec.port}", port=spec.port,
                          pid=process.pid, backend=self.name, process=process)

    def close(self) -> None:
        for fake in self.fakes:
            fake.close()
        for process in self.processes:
            process.kill()
            process.wait()


@pytest.fixture
def backend():
    made = ServedBackend()
    yield made
    made.close()


@pytest.fixture
def machine(monkeypatch):
    """A machine that allows ten GiB (and is not a smaller one: the room is the least of the limit and what the machine says it has, so the
    machine is made to say sixteen), and starts that wait for memory give up after a second."""
    from poolhouse import hub

    monkeypatch.setattr(hub, "machine_room", lambda: 16 * GIB)
    limits.changed(memory_bytes=10 * GIB)
    monkeypatch.setenv(admission.ENV_WAIT, "1")


def weights(tmp_path: Path, name: str, gib: float) -> Path:
    path = tmp_path / name
    with path.open("wb") as handle:
        handle.truncate(int(gib * GIB))
    return path


def manager(tmp_path: Path, backend: ServerBackend) -> ServerManager:
    return ServerManager(backend, state_file=tmp_path / "servers.json")


def spec(path: Path, **fields) -> ServerSpec:
    return ServerSpec(model=path, port=free_port(), context=4096, **fields)


def test_a_leased_server_reports_the_canned_id_and_the_file_it_holds(tmp_path, backend, machine):
    """Admission reads a server by what it says; a plumbing server says it is not a model."""
    path = weights(tmp_path, "qwen.gguf", 1)
    info = manager(tmp_path, backend).broker.take(spec(path))
    assert reported_models(info.base_url) == [CANNED_MODEL_ID]
    assert serving_params(info.base_url).model == "qwen.gguf"


def test_servers_that_fit_run_together_and_a_third_that_does_not_is_refused(
        tmp_path, backend, machine):
    told: list[str] = []
    first, second, third = (weights(tmp_path, f"m{n}.gguf", 3.6) for n in range(3))
    held = manager(tmp_path, backend)
    held.say = told.append

    a = held.broker.take(spec(first))
    b = held.broker.take(spec(second))
    assert a.port != b.port and procscan.alive(a.pid) and procscan.alive(b.pid)

    pinned(third)
    assert sentinel.default().verify_before_load(third, cached=True)
    began = time.monotonic()
    with pytest.raises(admission.AdmissionRefused) as why:
        held.broker.take(spec(third))
    said = str(why.value)
    assert 0.9 <= time.monotonic() - began < 5.0, "it waited for memory before refusing"
    assert "this server needs" in said and "m0.gguf" in said and "m1.gguf" in said
    assert len(backend.started) == 2
    assert sorted(recorded_servers(tmp_path / "servers.json")) == sorted([a.port, b.port])


def test_a_start_that_would_be_red_goes_ahead_when_memory_comes_free(tmp_path, backend,
                                                                      machine, monkeypatch):
    monkeypatch.setenv(admission.ENV_WAIT, "20")
    first, second, third = (weights(tmp_path, f"m{n}.gguf", 3.6) for n in range(3))
    held = manager(tmp_path, backend)
    a = held.broker.take(spec(first))
    held.broker.take(spec(second))
    threading.Timer(0.8, lambda: held.broker.drop(a)).start()

    began = time.monotonic()
    c = held.broker.take(spec(third))
    assert time.monotonic() - began >= 0.7
    assert procscan.alive(c.pid) and len(backend.started) == 3


def test_a_lease_of_a_process_that_has_ended_does_not_count_against_the_memory(
        tmp_path, backend, machine, serve_leases):
    gone = subprocess.Popen(["sleep", "120"])
    serve_leases.budget(admission.budget_mb())
    serve_leases.acquire([leasetable.memory(9 * 1024)], leasetable.Terms(tag="server.1", pid=gone.pid))
    with pytest.raises(admission.AdmissionRefused):
        manager(tmp_path, backend).broker.take(spec(weights(tmp_path, "m.gguf", 3.6)))
    gone.kill()
    gone.wait()

    info = manager(tmp_path, backend).broker.take(spec(weights(tmp_path, "m.gguf", 3.6)))
    assert procscan.alive(info.pid)


def test_a_server_left_by_a_process_that_has_gone_is_stopped_to_make_room(
        tmp_path, backend, machine, serve_leases):
    left = subprocess.Popen(["sleep", "120"])
    gone = subprocess.Popen(["true"])
    gone.wait()
    port = free_port()
    record_server(tmp_path / "servers.json", port, model="leaked.gguf", pid=left.pid, owner_pid=gone.pid)
    serve_leases.budget(admission.budget_mb())
    serve_leases.acquire([leasetable.memory(9 * 1024)], leasetable.Terms(tag=admission.tag_of(port), pid=left.pid))
    told: list[str] = []
    held = manager(tmp_path, backend)
    held.say = told.append
    try:
        info = held.broker.take(spec(weights(tmp_path, "m.gguf", 3.6)))
        left.wait(timeout=10)
        assert left.returncode is not None, "the leaked server was stopped"
        assert procscan.alive(info.pid)
        assert any("has exited" in line and str(left.pid) in line for line in told)
    finally:
        left.kill()
        left.wait()


def test_a_server_whose_owner_is_alive_is_never_stopped_for_room(tmp_path, backend, machine, serve_leases):
    held_by_someone = subprocess.Popen(["sleep", "120"])
    port = free_port()
    record_server(tmp_path / "servers.json", port, model="held.gguf", pid=held_by_someone.pid, owner_pid=os.getpid())
    serve_leases.budget(admission.budget_mb())
    serve_leases.acquire([leasetable.memory(9 * 1024)], leasetable.Terms(tag=admission.tag_of(port), pid=held_by_someone.pid))
    try:
        with pytest.raises(admission.AdmissionRefused):
            manager(tmp_path, backend).broker.take(spec(weights(tmp_path, "m.gguf", 3.6)))
        assert held_by_someone.poll() is None
    finally:
        held_by_someone.kill()
        held_by_someone.wait()


def test_a_second_lease_for_the_same_model_uses_the_server_already_up(tmp_path, backend,
                                                                       machine):
    path = weights(tmp_path, "m.gguf", 1)
    first = manager(tmp_path, backend).broker.take(spec(path))
    second = manager(tmp_path, backend).broker.take(spec(path))
    assert second.port == first.port and second.adopted
    assert len(backend.started) == 1


@pytest.mark.parametrize("asked", [{"context": 16384}, {"parallel": 4}, {"embedding": True}])
def test_a_server_that_does_not_fit_the_ask_is_not_reused(tmp_path, backend, machine, asked):
    path = weights(tmp_path, "m.gguf", 1)
    first = manager(tmp_path, backend).broker.take(spec(path))
    wanted = ServerSpec(model=path, port=free_port(), **{"context": 4096, **asked})
    second = manager(tmp_path, backend).broker.take(wanted)
    assert second.port != first.port
    assert len(backend.started) == 2


def test_another_model_is_never_reused(tmp_path, backend, machine):
    first = manager(tmp_path, backend).broker.take(spec(weights(tmp_path, "a.gguf", 1)))
    second = manager(tmp_path, backend).broker.take(spec(weights(tmp_path, "b.gguf", 1)))
    assert second.port != first.port and len(backend.started) == 2


def test_two_threads_asking_for_one_model_start_it_once(tmp_path, backend, machine):
    """The second asks while the first is still loading: it waits for that server."""
    started = backend.start

    def slowly(*args, **kwargs):
        time.sleep(1.0)
        return started(*args, **kwargs)

    backend.start = slowly
    path = weights(tmp_path, "m.gguf", 1)
    got: list[ServerInfo] = []
    threads = [threading.Thread(target=lambda: got.append(manager(tmp_path, backend).broker.take(
        spec(path)))) for _ in range(2)]
    for thread in threads:
        thread.start()
        time.sleep(0.2)
    for thread in threads:
        thread.join(timeout=30)
    assert len(backend.started) == 1
    assert len({info.port for info in got}) == 1 and sorted(i.adopted for i in got) == [False, True]


def test_a_lease_does_not_wait_for_a_different_model_that_is_loading(tmp_path, backend,
                                                                       machine):
    started = backend.start
    together = threading.Barrier(2)

    def slowly(*args, **kwargs):
        together.wait(timeout=10)
        return started(*args, **kwargs)

    backend.start = slowly
    paths = [weights(tmp_path, f"m{n}.gguf", 1) for n in range(2)]
    threads = [threading.Thread(target=lambda path=path: manager(tmp_path, backend).broker.take(
        spec(path))) for path in paths]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert len(backend.started) == 2
    assert not together.broken, "both model starts entered before either completed"


def test_two_processes_that_do_not_fit_together_do_not_both_start(tmp_path, machine,
                                                                    monkeypatch):
    """The second process is refused while the first, which has been killed, leaves its
    server running; then that leaked server is stopped and the second one starts."""
    binary = canned_binary(tmp_path)
    first = pinned(weights(tmp_path, "first.gguf", 6))
    second = weights(tmp_path, "second.gguf", 6)
    code = ("import sys, time\n"
            "import poolhouse.serve.unmanaged as u\n"
            "u.every_server = lambda: []\n"
            f"import poolhouse.hub as hub\nhub.machine_room = lambda: {16 * GIB}\n"   # the machine of the test, as in `machine`
            "from poolhouse.serve import LlamaServerBackend, ServerManager, ServerSpec, free_port\n"
            f"m = ServerManager(LlamaServerBackend(binary={str(binary)!r}))\n"
            "i = m.broker.take(ServerSpec(model=sys.argv[1], port=free_port(), context=512), "
            "preflight=False, timeout=60)\n"
            "print(i.pid, flush=True)\n"
            "time.sleep(120)\n")
    env = {**os.environ, "PYTHONPATH": SRC}
    holder = subprocess.Popen([sys.executable, "-c", code, str(first)], env=env,
                              stdout=subprocess.PIPE, text=True)
    assert holder.stdout is not None
    server_pid = int(holder.stdout.readline())
    mine = ServerManager(LlamaServerBackend(binary=binary))
    try:
        with pytest.raises(admission.AdmissionRefused, match="this server needs"):
            mine.broker.take(ServerSpec(model=second, port=free_port(), context=512),
                       preflight=False, timeout=60)
        assert procscan.alive(server_pid)

        holder.kill()
        holder.wait(timeout=10)
        info = mine.broker.take(ServerSpec(model=second, port=free_port(), context=512),
                          preflight=False, timeout=60)
        deadline = time.monotonic() + 10
        while procscan.alive(server_pid) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not procscan.alive(server_pid), "the server the dead process left was stopped"
        assert procscan.alive(info.pid)
    finally:
        holder.kill()
        mine.broker.stop_all()


def test_the_budget_is_the_red_share_of_what_the_machine_allows(machine, monkeypatch):
    from poolhouse import hub

    assert admission.budget_mb() == int(10 * 1024 * THRESHOLDS.red_at)
    limits.changed(memory_bytes=0)
    monkeypatch.setattr(hub, "machine_room", lambda: 12 * GIB)
    assert admission.budget_mb() == int(12 * 1024 * THRESHOLDS.red_at), "no limit given: what the machine says it allows"
    monkeypatch.setattr(hub, "machine_room", lambda: 0)
    assert admission.budget_mb() == 0, "a machine that will not say and no limit given: unknown"


def test_the_estimator_and_the_bars_share_one_pair_of_thresholds():
    import json

    from poolhouse import ui
    from poolhouse.serve import estimate
    from poolhouse.ui import verdict

    shipped = json.loads((ui.assets_dir() / "verdict.json").read_text(encoding="utf-8"))
    wanted = (shipped["yellow_at"], shipped["red_at"])
    assert wanted == (THRESHOLDS.yellow_at, THRESHOLDS.red_at)
    assert wanted == (estimate.YELLOW_AT, estimate.RED_AT)
    for share in (0.0, 0.5, 0.79, 0.8, 0.9, 0.94, 0.95, 1.2):
        assert estimate.rating(share) == verdict.verdict_of(share, 1.0), share


@pytest.mark.parametrize("field, asked", [
    ("cache_type_k", "q8_0"), ("cache_type_v", "q8_0"),
    ("spec_type", "draft-mtp"), ("draft", "/models/mtp-qwen.gguf"), ("mtp", True),
    ("chat_template_file", "/templates/shared.jinja"),
])
def test_reuse_requires_recorded_semantic_settings(field, asked):
    from dataclasses import replace

    spec = replace(ServerSpec(model="qwen.gguf"), **{field: asked})
    # a server records the cache it serves, which a spec naming none gets as q8_0
    served = {"cache_type_k": "q8_0", "cache_type_v": "q8_0"}
    assert not admission.compatible(spec, {}, [])
    assert not admission.compatible(spec, {**served, field: "" if field == "mtp" else "wrong"}, [])  # `mtp` is the head's name, "" for none
    assert admission.compatible(spec, {**served, field: asked}, [])


def test_compatible_draft_paths_can_name_the_same_installed_file(tmp_path):
    draft = tmp_path / "mtp-qwen.gguf"
    draft.write_bytes(b"GGUF")
    alias = tmp_path / "matching-head.gguf"
    alias.symlink_to(draft)
    spec = ServerSpec(model="qwen.gguf", draft=alias)
    assert admission.compatible(spec, {"draft": str(draft), "cache_type_k": "q8_0",
                                       "cache_type_v": "q8_0"}, [])


def test_chat_and_coding_share_matching_cache_but_not_different_cache(tmp_path, backend, machine):
    path = weights(tmp_path, "qwen.gguf", 1)
    managed = manager(tmp_path, backend)
    first = managed.broker.take(spec(path, cache_type_k="q8_0", cache_type_v="q8_0"))
    second = managed.broker.take(spec(path, cache_type_k="q8_0", cache_type_v="q8_0"))
    assert second.port == first.port and second.adopted
    assert len(backend.started) == 1
    third = managed.broker.take(spec(path, cache_type_k="q4_0", cache_type_v="q4_0"))
    assert third.port != first.port
    assert len(backend.started) == 2
    record = recorded_servers(tmp_path / "servers.json")[first.port]
    assert record["cache_type_k"] == record["cache_type_v"] == "q8_0"
