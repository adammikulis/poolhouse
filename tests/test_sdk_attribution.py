"""SDK launch metadata and environment plumbing only; no model behavior is substituted."""
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from poolhouse import harness, inplace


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


if __name__ == "__main__":
    unittest.main()
