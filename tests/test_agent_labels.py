"""Agent labels use explicit model and harness metadata, never identity-prefix guesses."""
import unittest
from types import SimpleNamespace

from poolhouse.workspace import agent_display


class AgentLabels(unittest.TestCase):
    def test_legacy_claude_identity_keeps_actual_qwen_model_and_opencode_harness(self):
        agent = SimpleNamespace(name="claude-abc123", model="Qwen3.8-Flash", harness="opencode", person=False)
        self.assertEqual(agent_display.label(agent), "Qwen3.8-Flash ? opencode (claude-abc123)")
        self.assertEqual(agent.name, "claude-abc123")

    def test_unknown_model_is_not_guessed_from_a_name_or_harness(self):
        agent = SimpleNamespace(name="claude-abc123", model="", harness="claude-code", person=False)
        self.assertEqual(agent_display.label(agent), "model unknown ? claude-code (claude-abc123)")
        agent.model = "<injected instruction>"
        agent.harness = "<injected instruction>"
        self.assertEqual(agent_display.label(agent), "model unknown ? harness unknown (claude-abc123)")

    def test_inferred_registration_is_never_presented_as_an_established_main(self):
        agent = SimpleNamespace(name="agent-abc123", parent="", provisional=True)
        shown = agent_display.describe(agent)
        self.assertEqual(shown["session_kind"], "provisional")
        agent.parent = "agent-parent"
        self.assertEqual(agent_display.describe(agent)["session_kind"], "provisional")
        agent.provisional = False
        self.assertEqual(agent_display.describe(agent)["session_kind"], "subagent")

    def test_person_is_not_presented_as_a_model(self):
        agent = SimpleNamespace(name="person-abc123", model="person", harness="poolhouse-ui", person=True)
        self.assertEqual(agent_display.label(agent), "Person (person-abc123)")


if __name__ == "__main__":
    unittest.main()
