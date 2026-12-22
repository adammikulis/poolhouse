"""Routine scoped testing and inventory use the existing reversible policy."""
import pytest

from poolhouse import coding_policy
from poolhouse.harnesspolicy import decide, workspace_authority
from poolhouse.interventions import Call


def test_queue_is_reversible_only_in_authorized_isolated_worktree(tmp_path):
    """Here a linked worktree; refused outside a checkout and with a runner that links elsewhere."""
    root = tmp_path / "worktree"
    (root / "scripts").mkdir(parents=True)
    (root / ".git").write_text("gitdir: elsewhere")
    (root / "scripts/testrun.py").write_text("# maintained runner")
    call = {"command": "poolhouse test fast tests/test_example.py -n 1"}
    module = {"command": "python -m poolhouse.cli test fast tests/test_example.py -n 1"}
    assert decide(coding_policy.Policy(coding_policy.GUARDED), Call("Bash", call), roots=[str(root)]).action == "allow"
    assert decide(coding_policy.Policy(coding_policy.READ_ONLY), Call("Bash", call), roots=[str(root)]).action == "deny"
    assert decide(coding_policy.Policy(coding_policy.GUARDED), Call("Bash", module), roots=[str(root)]).action == "allow"
    assert decide(coding_policy.Policy(coding_policy.GUARDED), Call("Bash", {"command": "poolhouse serve up"}), roots=[str(root)]).action != "allow"
    assert decide(coding_policy.Policy(coding_policy.GUARDED), Call("Bash", call), roots=[str(tmp_path)]).action == "deny"
    for line in ("./poolhouse test fast tests/test_example.py", "/tmp/x/poolhouse test fast tests/test_example.py",
                 "POOLHOUSE_TESTS=x poolhouse test fast tests/test_example.py",
                 "env POOLHOUSE_TESTS=x poolhouse test fast tests/test_example.py",
                 "export POOLHOUSE_TESTS=x; poolhouse test fast tests/test_example.py"):
        assert decide(coding_policy.Policy(coding_policy.GUARDED), Call("Bash", {"command": line}), roots=[str(root)]).action != "allow", line
    (root / "scripts/testrun.py").unlink()
    (root / "scripts/testrun.py").symlink_to(tmp_path / "outside")
    (tmp_path / "outside").write_text("other program")
    assert decide(coding_policy.Policy(coding_policy.GUARDED), Call("Bash", call), roots=[str(root)]).action == "deny"


def test_a_guarded_agent_runs_and_follows_the_tests_of_a_primary_checkout(tmp_path):
    (tmp_path / ".git").mkdir()

    def action(words):
        call = Call("Bash", {"command": f"poolhouse test {words}".strip()})
        return decide(coding_policy.Policy(coding_policy.GUARDED), call, roots=[str(tmp_path)]).action

    job = "20260101-000000-abcd"
    for words in ("fast", "quick", "full", "slow", "all tests/test_a.py", "gate", "submit all tests/test_a.py", "status",
                  f"wait {job}", f"result {job}"):
        assert action(words) == "allow", words
    for words in ("", f"stop {job}", "init", "devices", "heavy", "ratchet --update"):
        assert action(words) != "allow", words


def test_inventory_and_policy_source_reads_do_not_request_mutation_authority():
    assert decide(coding_policy.Policy(coding_policy.READ_ONLY), Call("Bash", {"command": "pyenv versions 2>/dev/null"})).action == "allow"
    assert decide(coding_policy.Policy(coding_policy.GUARDED), Call("Bash", {"command": "pyenv exec arbitrary-program"})).action == "deny"
    assert decide(coding_policy.Policy(coding_policy.READ_ONLY), Call("Bash", {"command": "git log -- src/poolhouse/sentinel/policy.py"})).action == "allow"
    assert decide(coding_policy.Policy(coding_policy.GUARDED), Call("Bash", {"command": "poolhouse-security mode off"})).action != "allow"


@pytest.mark.redteam
@pytest.mark.parametrize("command", [
    "pytest tests/test_one.py", "python -m pytest tests/test_one.py",
    "uv run pytest", "uv run --project . pytest",
    "poetry run pytest", "python -m unittest", "tox", "nox", "pytest --collect-only",
])
def test_consumer_test_commands_follow_execution_permissions_without_a_poolhouse_broker(command, tmp_path):
    decision = decide(coding_policy.Policy(coding_policy.GUARDED),
                      Call("Bash", {"command": command}), roots=[str(tmp_path)])
    assert decision.action != "deny", decision.reason
    assert "poolhouse test" not in decision.reason


@pytest.mark.redteam
def test_a_versioned_interpreter_the_classifier_does_not_know_is_refused_at_once_with_the_reason(tmp_path):
    decision = decide(coding_policy.Policy(coding_policy.GUARDED),
                      Call("Bash", {"command": "python3.13 -m pytest"}), roots=[str(tmp_path)])
    assert decision.action == "deny" and decision.label == "unsure"
    assert "python3.13 is a program the classifier does not know" in decision.reason


@pytest.mark.redteam
@pytest.mark.parametrize("command", ["pytest tests/test_one.py", "python -m unittest"])
def test_consumer_tests_still_require_write_permission(command):
    assert decide(coding_policy.Policy(coding_policy.READ_ONLY),
                  Call("Bash", {"command": command})).action == "deny"


@pytest.mark.redteam
@pytest.mark.parametrize("line", [
    "poolhouse-workspace --help", "poolhouse-workspace status", "poolhouse-workspace inbox",
    "poolhouse-workspace inbox --agent own", "poolhouse-workspace inbox --agent=own",
])
def test_workspace_default_identity_selection_needs_no_manual_selector_or_board(line):
    assert workspace_authority(line, "own") is None


@pytest.mark.redteam
@pytest.mark.parametrize("line", [
    "poolhouse-workspace inbox --agent other", "poolhouse-workspace inbox --agent=other",
    "poolhouse-workspace inbox --agent", "poolhouse-workspace inbox --agent=",
    "poolhouse-workspace inbox --agent own --agent other",
    "env POOLHOUSE_WORKSPACE_AGENT=other poolhouse-workspace inbox --agent other",
    "poolhouse-workspace inbox --token-file /tmp/other",
    "poolhouse-workspace inbox --token-file=/tmp/other",
])
def test_workspace_explicit_credential_selection_cannot_change_the_launcher_actor(line):
    assert workspace_authority(line, "own").action == "deny"
