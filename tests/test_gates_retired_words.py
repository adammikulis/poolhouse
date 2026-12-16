"""The retired words of the one-job rename: counted until their step lands, refused after, and every one named in the glossary.

A planted use of each retired word turns the gate red, a use in an allowlisted place does not, and a rule marked `landed` moves
from the budgeted count to the hard vocabulary check.
"""

from __future__ import annotations

import re
import shutil
import sys
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
from gates import glossary_words, retired_words  # noqa: E402

FILES = ("glossary-rules.toml", "glossary-allowlist.toml")
RULES = tomllib.loads((REPO / "contracts" / FILES[0]).read_text(encoding="utf-8"))["retired"]
GLOSSARY = (REPO / "docs" / "glossary.md").read_text(encoding="utf-8")
DESIGN = (REPO / "docs" / "design-job-rename.md").read_text(encoding="utf-8")

PLANTED = {
    "card": "the card is on the board",
    "task": "the board calls tasks.claim",
    "delegate": "a delegate runs it",
    "agent-task": "an agent task starts",
    "poolhouse-agent": "run poolhouse-agent start",
    "poolhouse-jobs": "run poolhouse-jobs status",
    "scheduled-job": "a scheduled job fires",
    "test-job": "the test job ended",
    "member-job": "a member job runs",
    "setup-job": "the setup job ended",
    "studio-run-record": "reads studio.run:abc",
    "job-state": "the run was cancelled",
}
JOB_MODULE = "src/poolhouse/jobs.py"


def tree(tmp_path: Path) -> Path:
    (tmp_path / "contracts").mkdir()
    for name in FILES:
        shutil.copy(REPO / "contracts" / name, tmp_path / "contracts" / name)
    return tmp_path


def plant(root: Path, where: str, text: str) -> None:
    (root / where).parent.mkdir(parents=True, exist_ok=True)
    (root / where).write_text(text + "\n", encoding="utf-8")


def found(root: Path) -> list[str]:
    return [f.detail for f in retired_words.find(root)]


LANDED = {r["name"] for r in RULES if r.get("landed")}


def test_every_retired_word_has_a_planted_case() -> None:
    assert {r["name"] for r in RULES} == set(PLANTED)


@pytest.mark.parametrize("name", sorted(PLANTED))
def test_a_planted_use_of_a_retired_word_is_counted(tmp_path: Path, name: str) -> None:
    """Counted by `retired-words` until its step lands, and failed by `glossary-words` once it has."""
    root = tree(tmp_path)
    plant(root, "src/poolhouse/cards_x.py" if name == "card" else JOB_MODULE, PLANTED[name])
    seen = [f.detail for f in (glossary_words if name in LANDED else retired_words).find(root)]
    assert [d for d in seen if d.endswith(f"({name})")], seen


@pytest.mark.parametrize("text", [
    "a discard pile", "the cardinality", "a taskbar is not a word here", "delegated authority", "poolhouse-agents",
    "a test of the job", "a member of the pool", "the setup of a job", "a scheduler runs jobs",
])
def test_an_ordinary_word_that_only_contains_one_is_not_counted(tmp_path: Path, text: str) -> None:
    root = tree(tmp_path)
    plant(root, JOB_MODULE, text)
    assert found(root) == []


def test_the_parts_of_an_identifier_are_found_and_counted_once_each(tmp_path: Path) -> None:
    root = tree(tmp_path)
    plant(root, "src/poolhouse/cards_x.py", "def cards_land(ProjectCard, delegates_of): pass")
    assert sorted(f.detail.split(" ")[0] for f in glossary_words.find(root) if f.detail.endswith(("(card)", "(delegate)"))) == [
        "ProjectCard", "cards_land", "delegates_of"]


@pytest.mark.parametrize("where, text", [
    ("src/poolhouse/serve/plan.py", "a larger card, or a model card"), ("app/native-approval/Card.swift", "the approval card"),
    ("src/poolhouse/fleet/web/components/x.html", '<div class="card">'), ("docs/x.md", "a task for the afternoon, the tasks list"),
    ("src/poolhouse/workspace/x.py", "self.tasks.append(task)"),
])
def test_the_ordinary_senses_of_card_and_task_are_not_counted(tmp_path: Path, where: str, text: str) -> None:
    root = tree(tmp_path)
    plant(root, where, text)
    assert found(root) == []


def test_the_board_work_request_names_are_counted(tmp_path: Path) -> None:
    root = tree(tmp_path)
    plant(root, "src/poolhouse/workspace/x.py", "import task_runtime\nimport poolhouse.board.tasks as domain_tasks")
    assert "task" in LANDED and found(root) == []
    assert sorted(f.detail.split(" ")[0] for f in glossary_words.find(root)) == ["domain_tasks", "poolhouse.board.tasks", "task_runtime"]


def test_the_job_state_words_are_refused_only_inside_the_job_modules(tmp_path: Path) -> None:
    root = tree(tmp_path)
    plant(root, "src/poolhouse/elsewhere.py", "the walk was interrupted and a flight was missed")
    assert glossary_words.find(root) == []
    plant(root, JOB_MODULE, "the run was interrupted")
    assert [f.detail for f in glossary_words.find(root)] == ["interrupted (job-state)"]


def test_an_allowlisted_place_is_not_counted_and_its_neighbour_is(tmp_path: Path) -> None:
    root = tree(tmp_path)
    plant(root, "app/poolhouse-node/src/gov/x.rs", "the signed act delegate")
    plant(root, "src/poolhouse/cards_run.py", "the delegate of a card")
    assert sorted(f.detail for f in glossary_words.find(root)) == ["card (card)", "delegate (delegate)"]
    path = root / "contracts" / FILES[1]
    path.write_text(path.read_text() + '\n[[retired_allow]]\npath = "src/poolhouse/cards_run.py"\n'
                    'names = ["card", "delegate"]\nreason = "a test of the allowance"\n')
    assert glossary_words.find(root) == []


def test_an_excluded_file_is_outside_the_count(tmp_path: Path) -> None:
    root = tree(tmp_path)
    plant(root, "CHANGELOG.md", "the card, the delegate, the task")
    assert found(root) == []


def test_a_rule_that_has_landed_fails_the_vocabulary_check_and_leaves_the_count(tmp_path: Path) -> None:
    root = tree(tmp_path)
    plant(root, JOB_MODULE, "the run was cancelled")
    assert found(root) == [] and [f.detail for f in glossary_words.find(root)] == ["cancelled (job-state)"]
    path = root / "contracts" / FILES[0]
    head, tail = path.read_text().split('name = "job-state"')
    path.write_text(head + 'name = "job-state"' + tail.replace("landed = true", "landed = false", 1))
    assert found(root) == ["cancelled (job-state)"] and glossary_words.find(root) == []


def test_the_card_rule_has_landed_for_every_file_and_the_other_senses_are_named_in_the_allowlist(tmp_path: Path) -> None:
    """J6: a job-meaning `card` anywhere is refused by `glossary-words`; the graphics card, a model's card, the approval card, a card of a
    page and a payment card stay where the allowlist names them."""
    assert "card" in LANDED
    root = tree(tmp_path)
    plant(root, "src/poolhouse/anywhere/new.py", "the card of the backlog")
    plant(root, "docs/anywhere.md", "a backlog card")
    assert [f.detail for f in glossary_words.find(root)] == ["card (card)", "card (card)"]
    for where, text in (("src/poolhouse/serve/plan.py", "a larger card"), ("src/poolhouse/hub/cards.py", "a model card"),
                        ("app/native-approval/Card.swift", "the approval card"), ("src/poolhouse/fleet/web/components/x.html", '<div class="card">'),
                        ("src/poolhouse/redact/audit.py", "CREDIT_CARD")):
        plant(root, where, text)
    assert [f.path for f in glossary_words.find(root)] == ["docs/anywhere.md", "src/poolhouse/anywhere/new.py"]


@pytest.mark.parametrize("change", [
    '\n[[retired]]\nname = "card"\nwords = ["x"]\nsay = "a"\nstep = "J1"\n',
    '\n[[retired]]\nname = "x"\nsay = "a"\nstep = "J1"\n',
    '\n[[retired]]\nname = "x"\nwords = ["x"]\npattern = "x"\nsay = "a"\nstep = "J1"\n',
    '\n[[retired]]\nname = "x"\npattern = "["\nsay = "a"\nstep = "J1"\n',
    '\n[[retired]]\nname = "x"\nwords = ["x"]\nsay = " "\nstep = "J1"\n',
])
def test_an_invalid_retired_rule_is_refused(tmp_path: Path, change: str) -> None:
    root = tree(tmp_path)
    path = root / "contracts" / FILES[0]
    path.write_text(path.read_text() + change)
    with pytest.raises(ValueError):
        retired_words.find(root)


def test_an_allowance_for_an_unknown_retired_word_is_refused(tmp_path: Path) -> None:
    root = tree(tmp_path)
    path = root / "contracts" / FILES[1]
    path.write_text(path.read_text() + '\n[[retired_allow]]\npath = "x.py"\nnames = ["nothing"]\nreason = "r"\n')
    with pytest.raises(ValueError):
        retired_words.find(root)


def test_every_allowance_says_why_and_still_matches_a_tracked_file() -> None:
    sys.path.insert(0, str(REPO / "scripts"))
    from gates._vocabulary import nomenclature
    lib = nomenclature()
    tracked = lib.tracked(REPO)
    allow = tomllib.loads((REPO / "contracts" / FILES[1]).read_text(encoding="utf-8"))["retired_allow"]
    import fnmatch
    for entry in allow:
        assert entry["reason"].strip() and entry["names"], entry
        for pattern in [entry["path"]] if isinstance(entry["path"], str) else entry["path"]:
            assert any(fnmatch.fnmatch(p, pattern) for p in tracked), f"{pattern} matches no tracked file"


def test_the_glossary_names_every_retired_word_and_the_design_names_its_step() -> None:
    steps = set(re.findall(r"^\| (J\d+) \|", DESIGN, re.M))
    assert steps == {f"J{n}" for n in range(11)}
    for rule in RULES:
        assert rule["step"] in steps, rule
        assert rule["say"].strip(), rule
    banned = GLOSSARY.split("## The banned words")[1].split("## Where the words")[0].lower()
    for word in ("card", "task", "delegate", "agent task", "poolhouse-agent", "poolhouse-jobs", "scheduled job", "test job",
                 "member job", "setup job", "studio's own run record", "cancelled", "interrupted", "missed", "windows job object", "build threads"):
        assert word in banned, word


@pytest.mark.parametrize("word", ["job", "run", "kind", "step", "build threads", "check"])
def test_the_glossary_defines_each_job_word_without_a_note_about_old_names(word: str) -> None:
    row = next((line for line in GLOSSARY.splitlines() if line.startswith(f"| **{word}** |")), "")
    assert row, word
    assert not re.search(r"Code today|code still uses", row), word
    assert "| **task** |" not in GLOSSARY


def test_every_rule_has_landed_and_the_count_is_zero() -> None:
    import json
    assert all(rule.get("landed") for rule in RULES)
    assert json.loads((REPO / "budgets.json").read_text(encoding="utf-8"))["retired-words"] == 0
