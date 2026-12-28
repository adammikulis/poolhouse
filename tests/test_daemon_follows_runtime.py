"""A running host moves onto the runtime `ensure` selected by itself, when nothing is running, and says where it stands.

Nothing here restarts a real service: the loop's restart is replaced, the host is a bare `DaemonRuntime` and the model server
is a plumbing-only stand-in that answers one probe (it is not a model and generates nothing).
"""

import http.server
import json
import os
import threading
import time
from types import SimpleNamespace

import pytest

from poolhouse import runtime_cli, runtime_deploy, runtime_host
from poolhouse.fleet import daemon_control, releases, updates
from poolhouse.fleet.daemon import DaemonRuntime
from poolhouse.lock import only_one
from tests.kit.ports import free_port

OLD, NEW = "1" * 40, "2" * 40


class PlumbingOnlySlots(http.server.BaseHTTPRequestHandler):
    """PLUMBING ONLY, not a model: answers the one `/slots` probe a host asks of a served port, with whatever `busy` says."""

    busy = False

    def do_GET(self):
        body = json.dumps([{"is_processing": type(self).busy}]).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        return


@pytest.fixture
def slots():
    PlumbingOnlySlots.busy = False
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), PlumbingOnlySlots)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


@pytest.fixture
def stop():
    """The end of a follow loop: set when the test is over, so a loop does not go on calling what a later test has replaced."""
    halt = threading.Event()
    yield halt
    halt.set()


def until(predicate, seconds=5.0):
    """Wait for ``predicate``; the follow loop is a thread that goes on looking, so a test cannot join it."""
    deadline = time.monotonic() + seconds
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.02)
    return predicate()


def a_host(tmp_path, port, *, busy=False, queued=0):
    """A bare host with one model server loaded and every other kind of work absent."""
    served = SimpleNamespace(port=port)
    record = tmp_path / "serving.json"
    record.write_text(json.dumps([{"port": port}]))
    host = object.__new__(DaemonRuntime)
    host.root, host.port = tmp_path, 8770
    host.settings = SimpleNamespace(auto_update=False, setup_done=True)
    host.httpd = SimpleNamespace(shutdown=lambda: None)
    host.runner = SimpleNamespace(status=lambda: {"busy": busy, "queued": queued})
    host.downloads = SimpleNamespace(active=lambda: [])
    host.interface = None
    host.web = False
    host.initial_setup = False
    host.bench_host = SimpleNamespace(measuring=lambda: False)
    host.serving = SimpleNamespace(path=record, all=lambda: [served], live=lambda: [served])
    host.environment = SimpleNamespace()
    host.managed_alignment = SimpleNamespace(start=lambda *a: None)
    host.announcer = None
    host.keepers = ()
    return host


def captured_follow(monkeypatch, host):
    """What the host hands `follow_runtime` when it starts its update loops."""
    seen = {}
    monkeypatch.setattr(updates, "follow_runtime", lambda **kwargs: seen.update(kwargs))
    monkeypatch.setattr(releases, "watch", lambda **kwargs: None)
    monkeypatch.setattr("poolhouse.hub.uploads.watch", lambda notice: None)
    host.updates()
    return seen


def test_a_model_that_is_loaded_but_idle_does_not_hold_the_host_back(tmp_path, monkeypatch, slots):
    host = a_host(tmp_path, slots)
    gate = captured_follow(monkeypatch, host)["in_the_way"]
    assert gate() == "", "a model server is its own process: the job-preserving restart leaves it running"
    PlumbingOnlySlots.busy = True
    assert "/slots" in gate(), "a model server that is busy, or does not answer its probe, is in the way and is named so"


def test_a_request_being_answered_holds_the_host_back(tmp_path, monkeypatch, slots):
    """The replacement would refuse every new request until this one ended, so the host moves between requests."""
    host = a_host(tmp_path, slots)
    gate = captured_follow(monkeypatch, host)["in_the_way"]
    said = []
    daemon_control.protected(lambda _handler: said.append(gate()), lambda: host.control)(SimpleNamespace(command="GET", path="/models"))
    assert said == ["a request is being answered"] and gate() == ""


def test_the_host_hands_its_served_models_over_when_it_follows(tmp_path, monkeypatch, slots, stop):
    """The restart ends this process, and a served model ends with it unless it was handed over first."""
    host = a_host(tmp_path, slots)
    done = []
    host.hosting = SimpleNamespace(hand_over=lambda: done.append("handed over"))
    leaving = captured_follow(monkeypatch, host)["leaving"]
    monkeypatch.undo()
    monkeypatch.setattr(updates, "selected_commit", lambda: NEW)
    monkeypatch.setattr(updates, "_installed_commit", lambda *_: OLD)
    monkeypatch.setattr(updates, "restart_after_update", lambda: done.append("restart") or "relaunched")
    updates.follow_runtime(in_the_way=lambda: "", leaving=leaving,
                           every=0.02, first_after_s=0, retry_after_s=60, stop=stop)
    assert until(lambda: "restart" in done) and done == ["handed over", "restart"]


def test_a_running_job_holds_the_host_back_and_is_named(tmp_path, monkeypatch, slots):
    gate = captured_follow(monkeypatch, a_host(tmp_path, slots, busy=True))["in_the_way"]
    assert gate() == "a job is running"


def test_a_queued_job_holds_the_host_back(tmp_path, monkeypatch, slots):
    gate = captured_follow(monkeypatch, a_host(tmp_path, slots, queued=2))["in_the_way"]
    assert gate() == "a job is running"


def test_the_host_follows_under_its_own_install_lock_and_no_model_drain(tmp_path, monkeypatch, slots):
    """The selected runtime is a new tree beside the old: following replaces nothing under a model, so it never drains the warm
    broker the way a wheel installed over the running code must."""
    seen = captured_follow(monkeypatch, a_host(tmp_path, slots))
    with seen["admission"](lambda: True):
        pass


def test_the_loop_says_why_it_waits_and_moves_at_once_when_nothing_is_running(tmp_path, monkeypatch, stop):
    selected, restarts, why = [NEW], [], ["a job is running"]
    monkeypatch.setattr(updates, "selected_commit", lambda: selected[0])
    monkeypatch.setattr(updates, "_installed_commit", lambda *_: OLD)
    monkeypatch.setattr(updates, "restart_after_update", lambda: restarts.append(selected[0]) or "launcher")
    updates.follow_runtime(in_the_way=lambda: why[0], every=0.05, first_after_s=0, retry_after_s=60, stop=stop)
    assert until(lambda: "a job is running" in updates.state()["following"])
    waiting = updates.state()["following"]
    assert NEW[:7] in waiting and "a job is running" in waiting and not restarts
    why[0] = ""
    assert until(lambda: restarts)
    assert restarts == [NEW] and NEW[:7] in updates.state()["following"]
    assert "a job is running" not in updates.state()["following"]


def test_a_host_on_the_selected_runtime_says_so(monkeypatch):
    monkeypatch.setattr(updates, "selected_commit", lambda: OLD)
    monkeypatch.setattr(updates, "_installed_commit", lambda *_: OLD)
    updates.follow_runtime(in_the_way=lambda: "", every=0.05, first_after_s=0, rounds=1).join(5)
    assert updates.state()["following"] == "on the selected runtime"


def test_the_host_line_says_where_the_host_stands():
    assert "not running" in runtime_host.line(None, NEW, 8770)
    assert "next start" in runtime_host.line(None, NEW, 8770)
    assert "the selected runtime" in runtime_host.line({"commit": NEW}, NEW, 8770)
    waiting = runtime_host.line({"commit": OLD, "following": f"moves to {NEW[:7]} when nothing is running: a job is running"}, NEW, 8770)
    assert OLD[:7] in waiting and "a job is running" in waiting and "restart-host" not in waiting
    assert OLD[:7] in runtime_host.line({"commit": OLD}, NEW, 8770)


def test_a_host_that_runs_without_answering_is_said_to_be_running(tmp_path):
    with only_one(tmp_path / "traind.lock", note="poolhouse-traind"):
        said = runtime_host.status(free_port(), tmp_path)
    assert "running but not answering" in said and f"pid {os.getpid()}" in said
    assert "not running" in runtime_host.status(free_port(), tmp_path)


def test_ensure_ends_by_saying_where_the_host_stands(monkeypatch):
    monkeypatch.setattr(runtime_host, "status", lambda port, root: f"host         {OLD[:7]} on port {port}; moves when idle")
    done = runtime_cli._with_host(runtime_deploy.Outcome("switched", NEW, "built"))
    assert done.action == "switched" and done.commit == NEW
    assert "built" in done.detail and "moves when idle" in done.detail


def test_a_port_no_host_of_this_state_root_holds_is_not_asked(tmp_path):
    """No launcher control record, no probe: the line never reads another process's answer on the port."""
    line = runtime_host.status(8770, tmp_path)
    assert "not running" in line and "8770" in line


def test_a_new_commit_selected_while_a_job_is_running_waits_for_the_job_then_moves(tmp_path, monkeypatch, slots, stop):
    """The real gate of a host with a job running, through the real loop: nothing restarts until the job ends, and the host says why."""
    host = a_host(tmp_path, slots, busy=True)
    gate = captured_follow(monkeypatch, host)["in_the_way"]
    monkeypatch.undo()
    restarts = []
    monkeypatch.setattr(updates, "selected_commit", lambda: NEW)
    monkeypatch.setattr(updates, "_installed_commit", lambda *_: OLD)
    monkeypatch.setattr(updates, "restart_after_update", lambda: restarts.append(NEW) or "launcher")
    updates.follow_runtime(in_the_way=gate, every=0.05, first_after_s=0, retry_after_s=60, stop=stop)
    assert until(lambda: "a job is running" in updates.state()["following"])
    time.sleep(0.3)
    assert restarts == [] and f"moves to {NEW[:7]} when nothing is running: a job is running" == updates.state()["following"]
    host.runner = SimpleNamespace(status=lambda: {"busy": False, "queued": 0})
    assert until(lambda: restarts)
    assert restarts == [NEW] and updates.state()["following"] == f"moving to {NEW[:7]}"


def test_a_restart_that_is_refused_leaves_the_host_looking_and_saying_what_it_waits_for(monkeypatch, stop):
    """The detached launcher can be refused (setup, a download or a benchmark began in the gap), and then this process is still here:
    the loop goes on, and `following` does not stay at "moving" for good."""
    restarts, why = [], [""]
    monkeypatch.setattr(updates, "selected_commit", lambda: NEW)
    monkeypatch.setattr(updates, "_installed_commit", lambda *_: OLD)
    monkeypatch.setattr(updates, "restart_after_update", lambda: restarts.append(NEW) or "launcher")
    thread = updates.follow_runtime(in_the_way=lambda: why[0], every=0.02, first_after_s=0, retry_after_s=0.2, stop=stop)
    assert until(lambda: restarts)
    why[0] = "a benchmark is measuring"
    assert until(lambda: "a benchmark is measuring" in updates.state()["following"]), "it still says what it waits for"
    assert thread.is_alive() and len(restarts) == 1, "and it does not start a second replacement while the first is being proved"
    why[0] = ""
    assert until(lambda: len(restarts) == 2), "once the work is gone it asks again"


def test_a_restart_that_started_is_not_asked_again_while_it_is_being_proved(monkeypatch, stop):
    restarts = []
    monkeypatch.setattr(updates, "selected_commit", lambda: NEW)
    monkeypatch.setattr(updates, "_installed_commit", lambda *_: OLD)
    monkeypatch.setattr(updates, "restart_after_update", lambda: restarts.append(NEW) or "launcher")
    updates.follow_runtime(in_the_way=lambda: "", every=0.02, first_after_s=0, retry_after_s=60, stop=stop)
    assert until(lambda: restarts)
    time.sleep(0.3)
    assert restarts == [NEW]
