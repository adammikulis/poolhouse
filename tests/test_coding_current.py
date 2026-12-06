"""Current coding policy gates bounded publication in the real conversation graph."""
from __future__ import annotations

import threading
from dataclasses import replace
from typing import ClassVar

import pytest

from poolhouse.fleet import conversation_graph as graph
from poolhouse.fleet.conversations import Conversations
from poolhouse.workspace import coding_turns


@pytest.fixture
def coding(tmp_path):
    store = Conversations(tmp_path / "chat")
    conversation = store.start("model-a", settings={"harness": "pi", "project_id": "a" * 32,
                                                    "permissions": "guarded"})
    return store, conversation, store.coding_state(conversation.id)


def test_raw_project_path_does_not_establish_registered_coding_scope(tmp_path):
    store = Conversations(tmp_path / "chat")
    with pytest.raises(ValueError, match="unknown conversation setting"):
        store.start(settings={"harness": "pi", "project": str(tmp_path)})


def test_preview_instructions_reach_worker_without_changing_user_history(coding, tmp_path, monkeypatch):
    from types import SimpleNamespace
    store, conversation, _ = coding
    project = tmp_path / "project"
    project.mkdir()
    launched = []
    class Process:
        def __init__(self, *, target, args, daemon):
            launched.append(args)
        def start(self):
            pass
    class Thread:
        def __init__(self, **kwargs):
            pass
        def start(self):
            pass
    context = SimpleNamespace(Queue=lambda **_: object(), Pipe=lambda: (object(), object()),
                              Event=lambda: object(), Process=Process)
    monkeypatch.setattr(coding_turns.multiprocessing, 'get_context', lambda _: context)
    monkeypatch.setattr(coding_turns.threading, 'Thread', Thread)
    monkeypatch.setattr(coding_turns.harnessing, 'installed_binary', lambda _: 'available')
    manager = coding_turns.Manager(store)
    monkeypatch.setattr(manager, '_parent', lambda _: 'owner-session')
    manager.start(conversation.id, 'Make a game', lambda *_: project, preview=True)
    assert 'public/' in launched[0][3] and 'Make a game' in launched[0][3]
    assert store.get(conversation.id).messages[-1].content == 'Make a game'


@pytest.mark.parametrize("field,value", [("model", "other"), ("permissions", "yolo"),
    ("execution_mode", "plan"), ("harness", "codex"), ("project_id", "b" * 32), ("context", 4096)])
def test_latest_saved_model_policy_and_resource_reject_stale_publication(coding, field, value):
    store, conversation, expected = coding
    update = {"model": value} if field == "model" else {"settings": {field: value}}
    store.update(conversation.id, expected_revision=0, **update)
    with pytest.raises(ValueError, match="session changed"), store.policy_guard(expected, current=lambda: True):
        pytest.fail("stale policy entered publication")


@pytest.mark.parametrize("revision", [True, False, -1, "0", 0.0])
def test_noninteger_or_negative_expected_revision_is_rejected(coding, revision):
    store, _, expected = coding
    with pytest.raises(ValueError, match="invalid coding"), store.policy_guard(replace(expected, revision=revision), current=lambda: True):
        pytest.fail("invalid revision entered publication")


def test_cid_is_part_of_binding_even_when_policy_matches(coding):
    store, conversation, expected = coding
    other = store.start(conversation.model, settings=conversation.settings)
    assert store.coding_state(other.id) != expected
    store.remove(conversation.id)
    with pytest.raises(ValueError, match="session changed"), store.policy_guard(expected, current=lambda: True):
        pytest.fail("removed session published")


@pytest.mark.parametrize("current", [False, 1, "yes", None])
def test_current_authority_must_be_literal_true(coding, current):
    store, _, expected = coding
    with pytest.raises(ValueError, match="session changed"), store.policy_guard(expected, current=lambda: current):
        pytest.fail("inactive identity published")


def test_exit_revocation_rolls_back_graph_receipt(coding):
    store, _, expected = coding
    checks = iter([True, False])
    with pytest.raises(ValueError, match="before publishing"), store.policy_guard(expected, current=lambda: next(checks)) as transaction:
        transaction.put_doc("coding-result", {"result": "should not persist"})
    with graph.opened(store.root) as transaction:
        assert transaction.get_doc("coding-result") is None


def test_retained_root_replacement_invalidates_publication(coding, tmp_path):
    store, _, expected = coding
    root = tmp_path / "project"
    root.mkdir()
    original = root.stat()
    root.rename(tmp_path / "displaced")
    root.mkdir()
    def current():
        return (root.stat().st_dev, root.stat().st_ino) == (original.st_dev, original.st_ino)
    with pytest.raises(ValueError, match="session changed"), store.policy_guard(expected, current=current):
        pytest.fail("replaced root published")


def test_replaced_root_is_refused_at_harness_spawn(coding, tmp_path):
    store, conversation, _ = coding
    project = tmp_path / "selected"
    project.mkdir()
    info = project.stat()
    identity = (info.st_dev, info.st_ino)
    project.rename(tmp_path / "original")
    project.mkdir()
    class Direct:
        config = None
        def popen(self, **kwargs):
            pytest.fail("a harness ran in the replacement folder")
    with pytest.raises(ValueError, match="selected project changed"):
        coding_turns.Manager(store)._process(coding_turns.Turn(conversation.id), Direct(),
            (tmp_path, "pi", "inspect", str(project), identity))


def test_deleting_chat_stops_its_turn_before_removing_history(coding):
    store, conversation, _ = coding
    manager = coding_turns.Manager(store)
    turn = coding_turns.Turn(conversation.id, state="running")
    called = []
    turn.cancel = lambda: called.append(store.get(conversation.id) is not None)
    manager.turns[conversation.id] = turn
    assert manager.remove(conversation.id)
    assert called == [True]
    assert store.get(conversation.id) is None


def test_worker_asks_parent_to_recheck_authority_before_launch(coding, tmp_path):
    store, conversation, _ = coding
    events = []
    class Output:
        def put(self, payload):
            events.append(payload)
    class Refused:
        def poll(self, timeout):
            return True
        def recv(self):
            return False
    class Direct:
        config = None
        def popen(self, **kwargs):
            pytest.fail("a revoked session launched a harness")
    turn = coding_turns.Turn(conversation.id, output=Output(), launch_authority=Refused())
    with pytest.raises(ValueError, match="session or selected project changed"):
        coding_turns.Manager(store)._process(turn, Direct(), (tmp_path, "pi", "inspect", str(tmp_path), None))
    assert events == [{"authorize_launch": True}]


def test_cancellation_during_authority_check_prevents_launch(coding, tmp_path):
    store, conversation, _ = coding
    class Output:
        def put(self, payload):
            pass
    turn = coding_turns.Turn(conversation.id, output=Output())
    class Authority:
        def poll(self, timeout):
            return True
        def recv(self):
            turn.cancelled.set()
            return True
    class Direct:
        config = None
        def popen(self, **kwargs):
            pytest.fail("a cancelled turn launched a harness")
    turn.launch_authority = Authority()
    assert coding_turns.Manager(store)._process(turn, Direct(), (tmp_path, "pi", "inspect", str(tmp_path), None)) == 0


def test_parent_refuses_launch_after_session_revocation(coding, tmp_path):
    import queue
    store, conversation, _ = coding
    messages = queue.Queue()
    messages.put({"authorize_launch": True})
    messages.close = lambda: None
    class Process:
        def is_alive(self):
            return False
        def join(self, timeout):
            pass
    class Authority:
        responses: ClassVar[list] = []
        def send(self, value):
            self.responses.append(value)
        def close(self):
            pass
    turn = coding_turns.Turn(conversation.id, process=Process())
    def revoked():
        raise PermissionError("session revoked")
    authority = Authority()
    coding_turns.Manager(store)._collect(turn, messages, authority, revoked)
    assert authority.responses == [False]


def test_cancelling_turn_cannot_authorize_launch(coding, tmp_path):
    import queue
    store, conversation, _ = coding
    messages = queue.Queue()
    messages.put({"authorize_launch": True})
    messages.close = lambda: None
    class Process:
        def is_alive(self):
            return False
        def join(self, timeout):
            pass
    class Authority:
        responses: ClassVar[list] = []
        def send(self, value):
            self.responses.append(value)
        def close(self):
            pass
    turn = coding_turns.Turn(conversation.id, state="cancelling", process=Process())
    authority = Authority()
    coding_turns.Manager(store)._collect(turn, messages, authority, lambda: True)
    assert authority.responses == [False]


def test_deletion_keeps_chat_if_worker_does_not_stop(coding):
    store, conversation, _ = coding
    class Alive:
        def is_alive(self):
            return True
    manager = coding_turns.Manager(store)
    turn = coding_turns.Turn(conversation.id, state="running", process=Alive())
    turn.cancel = lambda: None
    manager.turns[conversation.id] = turn
    with pytest.raises(RuntimeError, match="still running"):
        manager.remove(conversation.id)
    assert store.get(conversation.id) is not None


def test_concurrent_policy_change_cannot_cross_publication_guard(coding):
    store, conversation, expected = coding
    attempted, finished = threading.Event(), threading.Event()
    def update():
        attempted.set()
        store.update(conversation.id, expected_revision=0, settings={"execution_mode": "plan"})
        finished.set()
    thread = threading.Thread(target=update)
    with store.policy_guard(expected, current=lambda: True) as transaction:
        thread.start()
        assert attempted.wait(5)
        assert not finished.is_set()
        transaction.put_doc("coding-result", {"revision": 0})
    thread.join(5)
    assert finished.is_set()
    with pytest.raises(ValueError, match="session changed"), store.policy_guard(expected, current=lambda: True):
        pytest.fail("old revision was accepted again")


def test_turn_receipt_preserves_durable_workspace_and_tool_results(coding, monkeypatch):
    store, conversation, _ = coding
    retained = {"workspace": {"master": "parent-owned-snapshot"}, "tool_results": {"call-id": "immutable-result"}}
    with graph.opened(store.root) as transaction, transaction.transaction():
        transaction.put_doc(f"coding:{conversation.id}", retained)
    monkeypatch.setattr(coding_turns.coding, "launch_coding_agent", lambda *args, **kwargs: 0)
    manager = coding_turns.Manager(store)
    monkeypatch.setattr(manager, "_parent", lambda project: "test-parent")
    manager._run(coding_turns.Turn(conversation.id), conversation, "inspect the code", str(store.root.parent))
    with graph.opened(store.root) as transaction:
        saved = transaction.get_doc(f"coding:{conversation.id}")
    assert {key: saved[key] for key in retained} == retained
    assert saved["state"] == "completed"


def test_a_long_prompt_reaches_pi_on_stdin_and_never_on_the_command_line(tmp_path):
    import json
    import subprocess
    import sys

    prompt = "x" * 150000
    record = tmp_path / "seen.json"
    program = ("import json, sys; data = sys.stdin.buffer.read(); "
               f"open({str(record)!r}, 'w').write(json.dumps({{'stdin': len(data), 'argv': sys.argv}}))")

    class Confinement:
        config = None
        cwd = str(tmp_path)

        def popen(self, **options):
            return subprocess.Popen([sys.executable, "-c", program], **options)

    home = tmp_path / "home"
    home.mkdir()
    status = coding_turns.Manager(None)._process(coding_turns.Turn("chat"), Confinement(), (home, "pi", prompt, str(tmp_path), None))
    seen = json.loads(record.read_text())
    assert status == 0 and seen["stdin"] == len(prompt)
    assert all(prompt not in argument for argument in seen["argv"])
