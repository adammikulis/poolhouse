"""A model the app serves stays up, and stays held, when the daemon is replaced.

Real daemons, real launcher control, a real broker and a real server process. The llama-server each daemon finds in its state
folder is the canned protocol server (PLUMBING ONLY: it marks every reply `[CANNED RESPONSE, NOT A MODEL]`; no model runs).
"""

from __future__ import annotations

import time
from dataclasses import replace

import pytest
from booted_daemon import booted_daemon

from poolhouse import procscan
from poolhouse.fleet.daemon import load_or_create_token
from poolhouse.fleet.daemon_control import request_replacement
from poolhouse.fleet.launch import already_running
from poolhouse.fleet.serving import Hosting, ServeSettings, Serving
from poolhouse.http import Options, request_json
from poolhouse.ownership import lease_file, recorded_servers
from poolhouse.serve import LlamaServerBackend, ServerManager, exit_guard, free_port, inuse
from poolhouse.serve.broker import Broker
from poolhouse.serve.process import kill_process_tree
from poolhouse.testing.canned import canned_binary
from tests.kit.gguf import write_gguf
from tests.kit.until_helpers import until

pytest_plugins = ["serve_node"]
pytestmark = pytest.mark.usefixtures("serve_leases")

NAME = "qwen3-4b.gguf"


def a_machine(tmp_path):
    """A daemon's state folder holding one model and the server it runs it with."""
    root = tmp_path / "traind"
    (root / "llama").mkdir(parents=True)
    (root / "models").mkdir()
    canned_binary(root / "llama", name="llama-server")
    model = write_gguf(root / "models" / NAME, {"general.architecture": "llama", "llama.context_length": 8192})
    with model.open("r+b") as out:
        out.truncate(2 << 20)
    return root


def serve(port, root):
    """Ask the daemon, as the app does, to serve the model; the port it serves it on."""
    return request_json(f"http://127.0.0.1:{port}/serve", payload={"model": NAME, "context": 4096},
                        options=Options(token=load_or_create_token(root), timeout=60))["port"]


def holder(port):
    """Who the broker's records say holds the server on ``port``, in words."""
    return inuse.held_by(port, recorded_servers(lease_file()).get(port) or {}, lease_file())


def hosted(tmp_path):
    """A daemon's hosting with the model served, and the broker's record of the server."""
    root = a_machine(tmp_path)
    manager = ServerManager(LlamaServerBackend(binary=canned_binary(tmp_path)), state_file=lease_file())
    hosting = Hosting(root, Serving(root / "serving.json"), manager=manager)
    served = hosting.start(root / "models" / NAME, ServeSettings(context=4096)).port
    return hosting, served, recorded_servers(lease_file())[served]["pid"]


def test_a_daemon_that_was_not_replaced_after_all_still_ends_its_model(tmp_path):
    """A restart can fail once the models were handed over: the daemon's own exit then lets go of them."""
    hosting, _served, pid = hosted(tmp_path)
    hosting.hand_over()
    assert pid not in exit_guard.guarded()
    hosting.close()
    assert until(lambda: not procscan.alive(pid), seconds=30.0, poll_interval=0.05)


def test_the_successor_takes_back_only_the_server_that_was_handed_over(tmp_path):
    """One that has gone is not made up for with another server of the same model, which is someone else's."""
    hosting, served, pid = hosted(tmp_path)
    hosting.hand_over()
    other = hosting.manager.broker.take(replace(hosting.specs[served], port=free_port()), roam=False)
    assert other.pid != pid
    kill_process_tree(pid)
    assert until(lambda: not procscan.alive(pid), seconds=30.0, poll_interval=0.05)
    successor = Hosting(hosting.root, hosting.serving, manager=hosting.manager)
    successor.take_back()
    try:
        assert successor.leases == {} and procscan.alive(other.pid)
    finally:
        hosting.manager.broker.drop(other)


def test_the_served_model_is_still_up_and_held_by_the_daemon_that_replaced_its_own(tmp_path, monkeypatch):
    root = a_machine(tmp_path)
    monkeypatch.setenv("POOLHOUSE_MODEL_PATHS", str(root / "models"))
    with booted_daemon(root) as old:
        served = serve(old.port, root)
        pid = recorded_servers(lease_file())[served]["pid"]
        request_replacement(root, old.port, already_running(old.port), "next", restart="preserve")
        assert old.process.wait(timeout=60) == 0
    time.sleep(1.5)  # longer than the exit watchdog takes to see that its daemon has gone
    assert procscan.alive(pid), "the replaced daemon's exit left the served model up"

    with booted_daemon(root, port=old.port) as new:
        assert until(lambda: f"of pid {new.process.pid}" in holder(served), seconds=30.0, poll_interval=0.05), "its successor holds the lease again"
        broker = Broker(ServerManager(state_file=lease_file()), idle_s=0, scan=lambda: [])
        broker.adopt()
        assert broker.reap() == [] and procscan.alive(pid), "a broker that waits no idle time does not stop a held server"
        assert [one.port for one in Serving(root / "serving.json").live(force=True)] == [served]
    assert until(lambda: not procscan.alive(pid), seconds=30.0, poll_interval=0.05), "and the model still ends with the app that serves it"


def test_stopping_a_server_taken_back_from_the_replaced_daemon_ends_it(tmp_path, monkeypatch):
    """The successor only takes the server up, but it is its to stop: it is not borrowed."""
    root = a_machine(tmp_path)
    monkeypatch.setenv("POOLHOUSE_MODEL_PATHS", str(root / "models"))
    with booted_daemon(root) as old:
        served = serve(old.port, root)
        pid = recorded_servers(lease_file())[served]["pid"]
        request_replacement(root, old.port, already_running(old.port), "next", restart="preserve")
        assert old.process.wait(timeout=60) == 0
    successor = Hosting(root, Serving(root / "serving.json"))
    try:
        successor.take_back()
        assert list(successor.leases) == [served] and procscan.alive(pid)
        successor.stop(served)
        assert until(lambda: not procscan.alive(pid), seconds=30.0, poll_interval=0.05), "the server the app stopped is still up"
    finally:
        kill_process_tree(pid)
