"""A model server is started, reused and talked to through the broker and nothing else.

The first half reads the source: it finds every place that spawns a process, constructs the
proof a backend needs to launch, starts through the broker's launcher, or opens a connection to a
server, and fails on one it was not told about. The second half drives the broker lease and
`serve` and shows each reaching the broker.
"""

from __future__ import annotations

import ast
import inspect
from dataclasses import fields
from pathlib import Path

import pytest

from poolhouse.serve import broker_wire
from poolhouse.serve.backend import LlamaServerBackend, ServerInfo, ServerSpec
from poolhouse.serve.broker import Broker
from poolhouse.serve.broker_launch import Starting
from poolhouse.serve.broker_leasing import Leasing
from poolhouse.serve.manager import ServerManager, serve
from poolhouse.testing.fakes import FakeBackend

SRC = Path(__file__).resolve().parent.parent / "src" / "poolhouse"

LAUNCHERS = {"serve/backend.py", "serve/mlx_tree.py", "serve/python_engines.py", "serve/strata/backend.py"}
"""The modules that call `backend.launch`, the one function that starts a model server
process. Each calls it from a `start` that takes the manager's `Lease`."""

NAMES_A_SERVER_BINARY = {
    "serve/backend.py": "llama-server, started with a Lease",
    "serve/build_platform.py": "compiles llama.cpp",
    "serve/build_source.py": "compiles llama.cpp",
    "serve/llamacpp_compile.py": "compiles llama.cpp in the sandbox",
    "setup.py": "looks for the binary and installs",
}
"""Every module that starts a process and also names the llama-server binary, and why."""

CORE = "core.py"
"""The second owner of a server start: `poolhouse.core` serves one model for a program with no pool. It admits memory
under the machine's file lock, makes the `Lease`, opens the grant in one function (`_start`) and starts the backend
there, and no other module of it does."""

def parsed() -> dict[str, ast.Module]:
    return {path.relative_to(SRC).as_posix(): ast.parse(path.read_text(encoding="utf-8"))
            for path in sorted(SRC.rglob("*.py"))}


def calls(tree: ast.Module) -> list[ast.Call]:
    return [node for node in ast.walk(tree) if isinstance(node, ast.Call)]


def called_name(call: ast.Call) -> str:
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def dotted(call: ast.Call) -> str:
    func, parts = call.func, []
    while isinstance(func, ast.Attribute):
        parts.append(func.attr)
        func = func.value
    if isinstance(func, ast.Name):
        parts.append(func.id)
    return ".".join(reversed(parts))


SPAWN_CALLS = {"subprocess.Popen", "subprocess.run", "subprocess.call", "subprocess.check_call",
               "subprocess.check_output", "os.execv", "os.execve", "os.execvp", "os.spawnv",
               "os.posix_spawn", "asyncio.create_subprocess_exec",
               "asyncio.create_subprocess_shell", "Popen"}


def where(found: set[str]) -> str:
    return ", ".join(sorted(found)) or "nowhere"


def functions(tree: ast.Module) -> list[ast.FunctionDef]:
    return [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]


def test_a_server_process_is_only_launched_by_a_backend_holding_a_lease():
    found: set[str] = set()
    for name, tree in parsed().items():
        for fn in functions(tree):
            launches = [c for c in calls(ast.Module(body=fn.body, type_ignores=[]))
                        if called_name(c) == "launch" and any(k.arg == "log_path" for k in c.keywords)]
            if launches:
                found.add(name)
                if name != "serve/backend.py" or fn.name != "launch":
                    names = {called_name(c) for c in calls(ast.Module(body=fn.body, type_ignores=[]))}
                    assert "claim_port" in names, f"{name}:{fn.name} launches with no claim on the port"
    assert found <= LAUNCHERS, where(found - LAUNCHERS)


def test_only_the_known_modules_start_a_process_and_name_the_server_binary():
    found = set()
    for name, tree in parsed().items():
        spawns = any(dotted(c) in SPAWN_CALLS for c in calls(tree))
        names = any(isinstance(n, ast.Constant) and n.value in ("llama-server", "llama_server")
                    for n in ast.walk(tree)) or any(
            called_name(c) in ("require_binary", "find_binary") for c in calls(tree))
        if spawns and names:
            found.add(name)
    assert found == set(NAMES_A_SERVER_BINARY), (
        f"{where(found ^ set(NAMES_A_SERVER_BINARY))}: a module that starts a process and names "
        "llama-server starts it through ServerManager and the broker, or is listed with its reason")


def test_a_backend_is_only_started_by_the_brokers_launcher():
    """The broker's start is `Projecting._started`, a mixin of `broker_launch.Launcher` in its own module."""
    found = {name for name, tree in parsed().items()
             for c in calls(tree)
             if called_name(c) == "start" and any(k.arg == "lease" for k in c.keywords)}
    assert found == {"serve/projecting.py", CORE}, where(found)


def test_the_proof_a_backend_needs_is_only_made_by_the_manager():
    found = {name for name, tree in parsed().items()
             if name != "serve/backend.py"
             for c in calls(tree) if called_name(c) == "Lease"}
    assert found == {"serve/manager.py", CORE}, where(found)


def test_only_the_broker_starts_a_server_through_its_launcher():
    made = {name for name, tree in parsed().items() for c in calls(tree) if called_name(c) == "Launcher"}
    assert made == {"serve/broker.py"}, where(made)
    reached = {name for name, tree in parsed().items() for n in ast.walk(tree)
               if isinstance(n, ast.Attribute) and n.attr in ("launcher", "launchers", "_launcher_for")
               and (name.startswith("serve/") or "broker" in (getattr(n.value, "id", ""), getattr(n.value, "attr", "")))}
    assert reached == {"serve/broker.py", "serve/broker_stops.py"}, where(reached)


def test_the_grant_is_only_opened_by_the_broker():
    """`broker_grant` is what lets a `Lease` exist; opening it anywhere else is a start that
    no queue, admission or port choice stood behind."""
    found = {name for name, tree in parsed().items() for n in ast.walk(tree)
             if (isinstance(n, ast.Name) and n.id == "broker_grant")
             or (isinstance(n, ast.Attribute) and n.attr == "broker_grant")}
    assert found <= {"serve/grant.py", "serve/broker.py", CORE}, where(found)
    assert "serve/broker.py" in found


def test_the_core_opens_the_grant_once_and_only_to_start_a_backend():
    """The core's one `broker_grant` wraps the one `Lease` and the one `start` of `_start`: nothing else of the
    module may be inside a grant."""
    tree = parsed()[CORE]
    opened = [fn.name for fn in functions(tree)
              if any(isinstance(n, ast.Attribute) and n.attr == "broker_grant" for n in ast.walk(fn))]
    assert opened == ["_start"], where(set(opened))
    inside = [called_name(c) for fn in functions(tree) if fn.name == "_start" for c in calls(ast.Module(body=fn.body, type_ignores=[]))]
    assert inside.count("Lease") == 1 and inside.count("start") == 1


def test_the_up_command_reaches_a_server_only_through_a_lease():
    """`up` and `down` call the holder's helpers, never a launcher or a backend: the one way from the
    command line to a server is the broker's lease."""
    for name in ("serve/lifecycle_cli.py", "serve/holding.py"):
        reached = {called_name(c) for c in calls(parsed()[name])}
        assert not reached & {"Launcher", "launch", "Lease", "Popen", "claim_port"}, (
            f"{name}: {where(reached)}")
    assert "lease" not in {called_name(c) for c in calls(parsed()["serve/lifecycle_cli.py"])}
    assert "lease" in {called_name(c) for c in calls(parsed()["serve/holding.py"])}, (
        "the holder asks the broker for its lease")


def test_a_broker_is_only_built_where_the_machines_is_chosen():
    found = {name for name, tree in parsed().items()
             for c in calls(tree) if called_name(c) == "Broker"}
    assert found == {"serve/broker_wire.py"}, where(found)


def test_a_connection_to_a_server_goes_through_the_request_queue():
    """Model connections use the HTTP helper and the generation request queue."""
    opens = {name for name, tree in parsed().items()
             if any(dotted(c) in ("urllib.request.urlopen", "urlopen") for c in calls(tree))}
    assert opens == {"http.py"}, where(opens)
    guarded = {name for name, tree in parsed().items()
               if any(isinstance(node, ast.ImportFrom) and node.module == "poolhouse.http"
                      and any(alias.name == "_open" for alias in node.names)
                      for node in ast.walk(tree))}
    assert guarded == {"fleet/infer_proxy.py"}, where(guarded)
    proxy = parsed()["fleet/infer_proxy.py"]
    assert any(dotted(c) == "_open" for c in calls(proxy))
    assert any(dotted(c) == "gate.turn" for c in calls(proxy))
    http = parsed()["http.py"]
    assert sum(1 for c in calls(http) if dotted(c) == "gate.turn") == 1


class Recording(Leasing):
    """A broker that records what it was asked and starts nothing."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.taken = {}

    def start(self, spec, caller=None, *, timeout=None, options=None):
        self.asked.append("start")
        return ServerInfo(base_url="http://127.0.0.1:1", port=spec.port, pid=None,
                          backend="fake", lease=f"lease-{len(self.asked)}")

    def drop(self, info, **kwargs):
        self.asked.append("drop")
        self.taken.pop(info.lease, None)

    def detach(self, info):
        self.asked.append("detach")
        self.taken.pop(info.lease, None)


def recording(tmp_path) -> tuple[Recording, ServerManager]:
    broker = Recording()
    manager = broker.manager = ServerManager(FakeBackend(), state_file=tmp_path / "servers.json", broker=broker)
    return broker, manager


SPEC = ServerSpec(context=4096, model="m.gguf", port=1)


def test_a_block_and_a_held_lease_both_reach_the_broker(tmp_path):
    broker, manager = recording(tmp_path)
    with manager.broker.leased(SPEC):
        pass
    with manager.broker.leased(SPEC, keep=True):
        pass
    manager.broker.take(SPEC)
    manager.broker.stop_all()
    assert broker.asked == ["start", "drop", "start", "detach", "start", "drop"]


def test_serve_leases_from_the_managers_broker(tmp_path):
    broker, manager = recording(tmp_path)
    with serve("m.gguf", port=1, context=4096, manager=manager):
        assert broker.asked == ["start"]
    assert broker.asked == ["start", "drop"]


def test_a_manager_that_keeps_the_machines_records_uses_the_machines_broker(tmp_path, monkeypatch):
    monkeypatch.delenv(broker_wire.LOCAL_ENV)
    assert isinstance(ServerManager().broker, broker_wire.RemoteBroker)
    assert isinstance(ServerManager(LlamaServerBackend(build="mine")).broker, broker_wire.RemoteBroker)
    # a file to execute is never named to the machine's broker: a backend that names one is run in this process
    assert isinstance(ServerManager(LlamaServerBackend(binary="llama-server")).broker, Broker)
    assert isinstance(ServerManager(LlamaServerBackend(vendor_dir=tmp_path)).broker, Broker)
    own = ServerManager(FakeBackend(), state_file=tmp_path / "servers.json")
    assert isinstance(own.broker, Broker)


@pytest.mark.parametrize("backend", [{"binary": "/opt/anything"}, {"vendor_dir": "/opt"}, {"policy": "none"},
                                     {"sandboxed": False}, {"build": "../../opt/x"}, {"build": 3}])
def test_a_caller_of_the_machines_broker_cannot_name_a_file_to_execute_or_switch_the_sandbox_off(backend):
    with pytest.raises(ValueError):
        broker_wire.named_backend(backend)
    with pytest.raises(ValueError):
        broker_wire.wire_options({"backend": backend})


def test_a_named_build_and_a_sandbox_asked_for_pass_the_wire():
    assert broker_wire.named_backend({"build": "fork-1.2", "quiet": True, "sandboxed": True}) == {
        "build": "fork-1.2", "quiet": True, "sandboxed": True}


def test_no_flag_to_a_lease_skips_the_broker(tmp_path):
    flags = set(inspect.signature(Leasing.take).parameters) | {f.name for f in fields(Starting)}
    assert not {"broker", "direct", "bypass", "unmanaged"} & flags
    _, manager = recording(tmp_path)
    with pytest.raises(TypeError):
        manager.broker.take(SPEC, direct=True)
