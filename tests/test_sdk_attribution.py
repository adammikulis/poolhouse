"""SDK launch metadata and environment plumbing only; no model behavior is substituted."""
import os
import sys
import tempfile
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from conftest import on_a_fresh_thread
from test_harness import fake_sdk  # noqa: F401 (fixture)

from poolhouse import harness, inplace
from poolhouse.board import session as board_session

pytest_plugins = ["node_kit"]
MODEL = "CANNED-NOT-A-MODEL"


class SdkAttribution(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        environment = patch.dict(os.environ, {"POOLHOUSE_HOME":temporary.name})
        environment.start()
        self.addCleanup(environment.stop)

    def test_sdk_child_cannot_inherit_or_reinstate_the_callers_actor(self):
        parent = dict.fromkeys(inplace.IDENTITY, "parent-metadata-fixture")
        with patch.dict(os.environ, parent):
            child = harness._child_environment({"ANTHROPIC_MODEL":"CANNED-NOT-A-MODEL"}, parent)
            self.assertTrue(all(child[key] == "" for key in inplace.IDENTITY))
            self.assertTrue(all(os.environ[key] == value for key, value in parent.items()))

    def test_ordinary_options_cannot_redirect_the_leased_model_or_keep_a_cloud_key(self):
        leased = {"ANTHROPIC_BASE_URL":"http://127.0.0.1:1", "ANTHROPIC_MODEL":"CANNED-NOT-A-MODEL"}
        child = harness._child_environment(leased, {"ANTHROPIC_BASE_URL":"invalid-metadata-fixture", "ANTHROPIC_API_KEY":"not-a-key", "CUSTOM":"kept"})
        self.assertEqual(child["ANTHROPIC_BASE_URL"], leased["ANTHROPIC_BASE_URL"])
        self.assertEqual(child["ANTHROPIC_API_KEY"], "")
        self.assertEqual(child["CUSTOM"], "kept")

    def test_completed_actual_native_session_is_registered_as_the_callers_child(self):
        events = []
        class Parent:
            client = None
            def register(self, native):
                events.append((native.model, native.harness, native.id, native.inherit_model))
                return SimpleNamespace(name="owned-child-fixture",created=True)
            def retire(self, name):
                events.append(name)
        usage = harness.Usage(model="CANNED-NOT-A-MODEL", harness="claude-code", session_id="00000000-0000-4000-8000-000000000001")
        with patch.object(harness.board_session, "connect", return_value=Parent()), patch.object(harness.board_session, "find", return_value=""):
            harness._record_session(usage)
        self.assertEqual(events, [(usage.model,"claude-code",usage.session_id,False), "owned-child-fixture"])

    def test_existing_native_session_keeps_its_lifecycle(self):
        parent = SimpleNamespace(client=None, register=lambda native: self.fail("an existing session is not registered or retired"))
        usage = harness.Usage(model="CANNED-NOT-A-MODEL", harness="claude-code", session_id="00000000-0000-4000-8000-000000000001")
        with patch.object(harness.board_session, "connect", return_value=parent), patch.object(harness.board_session, "find", return_value="existing-session"):
            harness._record_session(usage)

    def test_missing_board_does_not_erase_sdk_metadata_or_block_the_result(self):
        from poolhouse.board.client import Denied
        usage = harness.Usage(model="CANNED-NOT-A-MODEL", harness="claude-code", session_id="00000000-0000-4000-8000-000000000001")
        with patch.object(harness.board_session, "connect", side_effect=Denied("denied","no board for this isolated fixture")):
            harness._record_session(usage)
        self.assertEqual((usage.model,usage.harness), ("CANNED-NOT-A-MODEL","claude-code"))

    def test_usage_records_model_executor_and_native_session_separately(self):
        message = SimpleNamespace(usage={"input_tokens":3,"output_tokens":2}, session_id="native-session-fixture", num_turns=1)
        usage = harness._usage_of(message, model="CANNED-NOT-A-MODEL", harness=harness.HARNESS)
        self.assertEqual((usage.model,usage.harness,usage.session_id), ("CANNED-NOT-A-MODEL","claude-code","native-session-fixture"))
        self.assertIn("model CANNED-NOT-A-MODEL; harness claude-code; session native-session-fixture", usage.said())
        self.assertEqual((usage.input_tokens,usage.output_tokens), (3,2))
        self.assertEqual((harness.Usage().model,harness.Usage().harness), ("",""))


def _canned_run(native_id):
    """The SDK's query replaced by one that ends at once with ``native_id`` as the session it ran: plumbing only, no model answers."""
    class Result:
        usage, num_turns, duration_ms, subtype, is_error, result = {}, 1, 0, "success", False, MODEL
        session_id = native_id

    Result.__name__ = "ResultMessage"

    async def query(*, prompt, options=None, transport=None):
        yield Result()

    sys.modules["claude_agent_sdk"].query = query


def _ask(monkeypatch):
    """One ``ask`` through the canned SDK: the native session id it returned and every warning it gave."""
    warned = []
    monkeypatch.setattr(harness, "warn", warned.append)
    native_id = str(uuid.uuid4())
    _canned_run(native_id)
    answer = on_a_fresh_thread(harness.Harness("http://127.0.0.1:1", MODEL).ask, "plumbing only")
    assert (answer.spent.model, answer.spent.harness, answer.spent.session_id) == (MODEL, "claude-code", native_id)
    return native_id, warned


def test_the_options_the_sdk_is_given_clear_the_callers_actor_and_keep_the_lease(fake_sdk, monkeypatch):  # noqa: F811
    parent = dict.fromkeys(inplace.IDENTITY, "parent-metadata-fixture")
    for name, value in parent.items():
        monkeypatch.setenv(name, value)
    over = {**parent, "ANTHROPIC_BASE_URL": "invalid-metadata-fixture", "ANTHROPIC_API_KEY": "not-a-key", "CUSTOM": "kept"}
    harness.Harness("http://127.0.0.1:1", MODEL, options={"env": over}).configured()
    env = fake_sdk["options"]["env"]
    assert {name: env.get(name) for name in inplace.IDENTITY} == dict.fromkeys(inplace.IDENTITY, "")
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:1" and env["ANTHROPIC_API_KEY"] == "" and env["CUSTOM"] == "kept"


def test_ask_records_the_session_the_sdk_returned_under_the_caller(fake_sdk, workspace_node, monkeypatch):  # noqa: F811
    caller = workspace_node.member("caller")
    for name in inplace.IDENTITY:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("POOLHOUSE_WORKSPACE_AGENT", caller.name)
    registered = []
    real = board_session.register

    def register(client, board, native, *args, **kwargs):
        made = real(client, board, native, *args, **kwargs)
        registered.append((native.model, native.harness, native.id, made.parent))
        return made

    monkeypatch.setattr(board_session, "register", register)  # watches the real registration on the real node
    native_id, warned = _ask(monkeypatch)
    assert registered == [(MODEL, "claude-code", native_id, caller.name)] and warned == []


def test_a_standalone_ask_with_no_node_says_nothing(fake_sdk, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path))
    for name in (*inplace.IDENTITY, "POOLHOUSE_BOARD"):
        monkeypatch.delenv(name, raising=False)
    assert _ask(monkeypatch)[1] == []


def test_a_standalone_ask_beside_a_node_with_no_session_says_nothing(fake_sdk, workspace_node, monkeypatch):  # noqa: F811
    for name in inplace.IDENTITY:
        monkeypatch.delenv(name, raising=False)
    assert [_ask(monkeypatch)[1] for _ in range(2)] == [[], []]


def test_a_caller_with_a_session_is_told_when_its_record_fails(fake_sdk, workspace_node, monkeypatch):  # noqa: F811
    caller = workspace_node.member("caller")
    for name in inplace.IDENTITY:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("POOLHOUSE_WORKSPACE_AGENT", caller.name)

    def refused(*args, **kwargs):
        raise OSError("isolated fixture: the registration did not reach the node")

    monkeypatch.setattr(board_session, "register", refused)
    warned = _ask(monkeypatch)[1]
    assert len(warned) == 1 and "could not be recorded" in warned[0]


if __name__ == "__main__":
    unittest.main()
