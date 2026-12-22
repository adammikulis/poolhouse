"""Landing a job's accepted work with one command: push, pull request, the lead's review of the commit it graded, the required checks, the merge with
the exact command, then the primary checkout and the runtime. The judgement is never skipped: only accepted work is proposed, a moved head or a
failed check lands nothing, and what failed waits on the job for the next lead. Git is real; GitHub, the review script and the sync are the
`GitHub` below, which records each command line, since a test reaches no public service."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from backlog_kit import committed, git, project, spec, work
from test_backlog_run import Computer, ended, release

from poolhouse import (
    agent_job_grade,
    agent_job_record,
    agent_jobs,
    backlog_cli,
    backlog_land,
    backlog_ledger,
    backlog_run,
    job_cli,
)


class GitHub:
    """What `gh`, the push, `scripts/lead-review` and `scripts/primary_sync.py` answer; git itself runs for real."""

    def __init__(self) -> None:
        self.asked: list[list[str]] = []
        self.checks = [{"name": "gates", "bucket": "pending"}, {"name": "lead-review", "bucket": "pass"}]
        self.state, self.head, self.merged, self.base = "OPEN", "", "", "dev"
        self.heads: dict[str, str] = {}
        """The head of each pull request opened here, by its number; `head`, when set, is the head of whichever is asked about."""
        self.meanwhile: dict[str, Callable[[], object]] = {}
        """What someone else does, once, while the command so named (`pr view`, `lead-review`) is running."""
        self.review_refuses = ""

    def __call__(self, words: list[str], cwd: Path) -> tuple[int, str]:
        self.asked.append(words)
        if words[0] == "git" and words[1] != "push":
            done = subprocess.run(words, cwd=cwd, capture_output=True, text=True, check=False)
            return done.returncode, done.stdout + done.stderr
        if words[0] == "git":
            return 0, ""
        if words[0] == sys.executable and words[1].endswith("lead-review"):
            self.meanwhile.pop("lead-review", lambda: None)()
            return (1, self.review_refuses) if self.review_refuses else (0, f"review recorded for pull request {words[2]}")
        if words[0] == sys.executable:
            return 0, "primary-sync: the primary checkout moved"
        verb = " ".join(words[1:3])
        self.meanwhile.pop(verb, lambda: None)()
        if verb == "pr list":
            return 0, "[]"
        if verb == "pr create":
            number = str(7 + len(self.heads))
            self.heads[number] = git(cwd, "rev-parse", f"refs/heads/{words[words.index('--head') + 1]}")
            return 0, f"https://github.com/someone/project/pull/{number}"
        if verb == "pr checks":
            return 0, json.dumps(self.checks)
        if verb == "pr view":
            return 0, json.dumps({"state": self.state, "headRefOid": self.head or self.heads.get(words[3], ""), "baseRefName": self.base,
                                  "mergeCommit": {"oid": self.merged} if self.merged else None})
        if verb == "pr merge":
            self.state, self.merged = "MERGED", "f" * 40
            return 0, ""
        raise AssertionError(words)


@pytest.fixture
def accepted(tmp_path, monkeypatch):
    """A project whose job a lead's checked grade accepted: its ledger, and the agent's branch at the graded commit."""
    root = project(tmp_path / "project")
    spec(root, "junk-job")
    (root / "scripts").mkdir()
    (root / "scripts" / "lead-review").write_text("# the project's review command\n", encoding="utf-8")
    (root / "scripts" / "primary_sync.py").write_text("# the project's sync\n", encoding="utf-8")
    monkeypatch.setenv("POOLHOUSE_DEV_BRANCH", "dev")
    monkeypatch.setattr(agent_job_record, "alive", lambda _name: True)
    committed(root)
    release(root)
    computer = Computer()
    backlog_run.step(root, computer.host())
    commit = ended("run-1")
    git(root, "branch", "agent/run-1", commit)
    backlog_run.step(root, computer.host())
    made = agent_job_grade.entry(("a-lead", "claude"), "correct", "the file is gone", ["test ! -e junk.txt => exit 0"], None)
    agent_job_record.keep("run-1", grade=made)
    assert "accepted" in backlog_ledger.graded(root, "junk-job", "run-1", made)
    return root, commit


def landing(root: Path) -> dict:
    return backlog_ledger.read(root)["jobs"]["junk-job"].get("landing") or {}


def test_land_pushes_opens_records_the_review_of_the_graded_commit_and_merges_once_the_required_checks_pass(accepted):
    root, commit = accepted
    github = GitHub()
    github.head = commit
    said = backlog_land.propose(root, "junk-job", "a-lead", call=github)
    assert "pull request 7 is open and reviewed" in said
    assert ["git", "push", "origin", "refs/heads/agent/run-1:refs/heads/agent/run-1"] in github.asked
    [create] = [words for words in github.asked if words[1:3] == ["pr", "create"]]
    assert create[create.index("--base") + 1] == "dev" and "Author-agent: run-1" in create[create.index("--body") + 1]
    [review] = [words for words in github.asked if words[0] == sys.executable]
    assert review[2:6] == ["7", commit, "--verdict", "accept"] and "the file is gone" in review[-1] and "exit 0" in review[-1]
    assert landing(root)["state"] == "checks"
    assert backlog_land.advance(root, call=github) == ["job junk-job: pull request 7 checks: waiting for gates"]
    assert not [words for words in github.asked if words[1:3] == ["pr", "merge"]], "nothing merges before the checks pass"
    github.checks[0]["bucket"] = "pass"
    [moved] = backlog_land.advance(root, call=github)
    assert moved.startswith("job junk-job: pull request 7 merged") and landing(root)["merged"] == "f" * 40
    [merge] = [words for words in github.asked if words[1:3] == ["pr", "merge"]]
    assert merge == ["gh", "pr", "merge", "7", "--merge", "--match-head-commit", commit], "the exact command, never --admin"
    sync = [words for words in github.asked if words[0] == sys.executable and words[1].endswith("primary_sync.py")]
    assert sync == [[sys.executable, str(root / "scripts" / "primary_sync.py"), "--dev", "dev", "--sha", "f" * 40]]
    assert backlog_land.advance(root, call=github) == [], "a merged job is done"


@pytest.mark.parametrize(("change", "why"), [({"checks": [{"name": "gates", "bucket": "fail"}]}, "required check(s) failed: gates"),
                                             ({"head": "e" * 40}, "a new commit needs a new grade and review"),
                                             ({"state": "CLOSED"}, "is closed")])
def test_a_failed_check_a_moved_head_or_a_closed_request_lands_nothing_and_waits_for_a_lead(accepted, change, why):
    root, commit = accepted
    github = GitHub()
    github.head = commit
    backlog_land.propose(root, "junk-job", "a-lead", call=github)
    for name, value in change.items():
        setattr(github, name, value)
    [moved] = backlog_land.advance(root, call=github)
    assert why in moved and landing(root)["state"] == "failed"
    assert not [words for words in github.asked if words[1:3] == ["pr", "merge"]]
    assert any("did not land" in line and why in line for line in backlog_run.needs(root)), backlog_run.needs(root)


def test_only_work_a_lead_accepted_at_the_commit_it_graded_is_proposed(accepted):
    root, commit = accepted
    github = GitHub()
    git(root, "branch", "-f", "agent/run-1", work(root, commit, {"more.txt": "more"}))
    with pytest.raises(ValueError, match="a new commit needs a new grade"):
        backlog_land.propose(root, "junk-job", "a-lead", call=github)
    backlog_ledger.edit(root, lambda ledger: ledger["jobs"]["junk-job"].update(state="review"))
    with pytest.raises(ValueError, match="accepts it before it lands"):
        backlog_land.propose(root, "junk-job", "a-lead", call=github)
    assert [words[0] for words in github.asked] == ["git"], "nothing was pushed or opened"


def test_the_review_is_recorded_only_by_the_lead_whose_checked_grade_accepted_the_work(accepted):
    root, commit = accepted
    github = GitHub()
    github.head = commit
    with pytest.raises(ValueError, match="the lead that accepted the work lands it"):
        backlog_land.propose(root, "junk-job", "another-lead", call=github)
    assert github.asked == [], "nothing was pushed, opened or reviewed"


def test_a_refused_review_leaves_the_job_unlanded(accepted):
    root, commit = accepted
    github = GitHub()
    github.head, github.review_refuses = commit, "lead-review: a-lead is an author of this pull request"
    with pytest.raises(ValueError, match="is an author"):
        backlog_land.propose(root, "junk-job", "a-lead", call=github)
    assert landing(root) == {}


def test_jobs_land_is_one_command_that_returns_when_it_merged(accepted, monkeypatch, capsys):
    root, commit = accepted
    github = GitHub()
    github.head = commit
    github.checks[0]["bucket"] = "pass"
    monkeypatch.setattr(backlog_cli, "_leads", lambda _action: None)
    monkeypatch.setattr(backlog_cli, "_me", lambda _root: "a-lead")
    assert backlog_cli.land(root, "junk-job", sleep=lambda _s: None, call=github) == 0
    heard = capsys.readouterr().out
    assert "reviewed at" in heard and "merged" in heard and landing(root)["state"] == "merged"


@pytest.fixture
def lead(monkeypatch):
    """A lead named `a-lead` runs the command: who may run one is covered on a real node in `tests/test_backlog_lead.py`."""
    monkeypatch.setattr(backlog_cli, "_leads", lambda _action: None)
    monkeypatch.setattr(backlog_cli, "_me", lambda _root: "a-lead")


def merges(github: GitHub) -> list[list[str]]:
    return [words for words in github.asked if words[1:3] == ["pr", "merge"]]


def proposed(root: Path, commit: str, checks: str = "pass") -> GitHub:
    """The accepted work proposed by `a-lead`: its pull request is open and reviewed, and its other required check stands at ``checks``."""
    github = GitHub()
    github.head = commit
    backlog_land.propose(root, "junk-job", "a-lead", call=github)
    github.checks[0]["bucket"] = checks
    return github


def graded(root: Path, grader: str, verdict: str, *, name: str = "run-1", checked: bool = True, **more) -> str:
    """What a lead's grade of agent_jobs ``name`` is kept as, and what it does to the job."""
    made = agent_job_grade.entry((grader, "claude"), verdict, "as it was read", ["test ! -e junk.txt => exit 0"] if checked else [], None)
    agent_job_record.keep(name, grade=made)
    return backlog_ledger.graded(root, "junk-job", name, made, **more)


def entry(root: Path) -> dict:
    return backlog_ledger.read(root)["jobs"].get("junk-job") or {}


def held(root: Path) -> None:
    backlog_ledger.edit(root, lambda ledger: ledger.update(hold="no landing for now"))


def retried(root: Path) -> None:
    assert job_cli.main(["backlog", "retry", "junk-job", "--project", str(root)]) == 0


def dropped(root: Path) -> None:
    backlog_ledger.landed(root, set())   # a listing in a checkout that no longer has the job's file


def second_run(root: Path) -> None:
    """The job's next run, started by the runner."""
    computer = Computer()
    computer.asked.append([])   # the first run was run-1
    assert backlog_run.step(root, computer.host())[0] == "launched"


def once(then: Callable[[], object]) -> Callable[[float], None]:
    """The `sleep` of a `backlog land` during whose first wait ``then`` happens; a second wait is the one that must not be."""
    waited: list[float] = []

    def sleep(seconds: float) -> None:
        assert not waited, "`backlog land` went on waiting for a landing that nothing will move"
        waited.append(seconds)
        then()

    return sleep


def test_a_retried_job_lands_its_new_work_and_never_the_pull_request_it_discarded(accepted, lead, capsys):
    root, old = accepted
    github = proposed(root, old, "pending")
    github.head = ""   # each pull request has the head of its own branch
    retried(root)
    assert landing(root) == {} and "pull request 7" in capsys.readouterr().out, "the lead is told of the request left open"
    second_run(root)
    new = ended("run-2")
    git(root, "branch", "agent/run-2", new)
    backlog_run.step(root, Computer().host())
    assert "accepted" in graded(root, "a-lead", "correct", name="run-2")
    github.checks[0]["bucket"] = "pass"
    assert backlog_cli.land(root, "junk-job", sleep=once(lambda: None), call=github) == 0
    assert ["git", "push", "origin", "refs/heads/agent/run-2:refs/heads/agent/run-2"] in github.asked
    assert [(words[3], words[-1]) for words in merges(github)] == [("8", new)] and new != old


def test_a_new_run_of_a_job_starts_with_no_landing_of_the_work_before_it(accepted):
    root, commit = accepted
    proposed(root, commit)
    backlog_ledger.edit(root, lambda ledger: ledger["jobs"]["junk-job"].update(state=""))
    second_run(root)
    assert not entry(root).get("landing")


@pytest.mark.parametrize("change", [{"commit": "e" * 40}, {"agent": "run-9"}], ids=["another commit", "another agent"])
def test_only_the_landing_of_the_work_the_job_holds_now_is_merged(accepted, change):
    root, commit = accepted
    github = proposed(root, commit)
    backlog_ledger.edit(root, lambda ledger: ledger["jobs"]["junk-job"].update(change))
    assert backlog_land.advance(root, call=github) == [] and merges(github) == []
    assert any("accepted; `poolhouse job backlog land junk-job`" in line for line in backlog_run.needs(root)), backlog_run.needs(root)


@pytest.mark.parametrize(("verdict", "checked"), [("wrong", True), ("partly", False)])
def test_a_leads_lower_grade_withdraws_a_proposed_landing(accepted, verdict, checked):
    root, commit = accepted
    github = proposed(root, commit)
    told = graded(root, "another-lead", verdict, checked=checked)
    assert "rejected" in told and "pull request 7" in told
    assert entry(root)["state"] == "" and landing(root) == {} and entry(root)["reasons"] == [f"{verdict}: as it was read"]
    assert backlog_land.advance(root, call=github) == [] and merges(github) == []


def test_a_lower_grade_after_the_merge_withdraws_nothing_and_says_so(accepted):
    root, commit = accepted
    github = proposed(root, commit)
    backlog_land.advance(root, call=github)
    told = graded(root, "a-lead", "wrong")
    assert "has merged" in told and entry(root)["state"] == "accepted" and landing(root)["state"] == "merged"


@pytest.mark.parametrize("stated", ["", "No landing until the speed changes land."], ids=["held by a lead", "a reason the project states"])
def test_a_held_project_lands_nothing_until_it_is_released_again(accepted, lead, stated):
    root, commit = accepted
    github = proposed(root, commit)
    if stated:
        (root / "docs" / "jobs" / "hold.txt").write_text(stated + "\n", encoding="utf-8")
    else:
        held(root)
    host = Computer().host()
    host.land = lambda project: backlog_land.advance(project, call=github)
    assert backlog_run.step(root, host)[0] == "held" and merges(github) == [], "the runner lands nothing either"
    with pytest.raises(ValueError, match="held"):
        backlog_cli.land(root, "junk-job", sleep=once(lambda: None), call=github)
    release(root, stated=stated)
    [moved] = backlog_land.advance(root, call=github)
    assert "merged" in moved and len(merges(github)) == 1


def test_nothing_is_proposed_while_the_jobs_are_held(accepted):
    root, _commit = accepted
    held(root)
    github = GitHub()
    with pytest.raises(ValueError, match="held"):
        backlog_land.propose(root, "junk-job", "a-lead", call=github)
    assert github.asked == []


def test_jobs_land_stops_waiting_when_the_jobs_are_held(accepted, lead, capsys):
    root, commit = accepted
    github = GitHub()
    github.head = commit
    assert backlog_cli.land(root, "junk-job", sleep=once(lambda: held(root)), call=github) == 1
    assert "held" in capsys.readouterr().out and merges(github) == []


def test_jobs_land_ends_when_the_runner_merged_and_dropped_the_job_it_waits_for(accepted, lead, capsys):
    root, commit = accepted
    github = GitHub()
    github.head = commit

    def runner() -> None:
        github.checks[0]["bucket"] = "pass"
        backlog_land.advance(root, call=github)
        dropped(root)   # its listing, after the merged change deleted the job's file

    assert backlog_cli.land(root, "junk-job", sleep=once(runner), call=github) == 0
    assert "pull request 7 merged" in capsys.readouterr().out and len(merges(github)) == 1


@pytest.mark.parametrize("gone", [lambda root: graded(root, "another-lead", "wrong"), retried, dropped], ids=["graded lower", "retried", "dropped"])
def test_jobs_land_ends_when_the_landing_it_waits_for_is_withdrawn(accepted, lead, capsys, gone):
    root, commit = accepted
    github = GitHub()
    github.head = commit
    assert backlog_cli.land(root, "junk-job", sleep=once(lambda: gone(root)), call=github) == 1
    assert "no longer lands pull request 7" in capsys.readouterr().out and merges(github) == []


@pytest.mark.parametrize("during", ["pr view", "pr merge"])
def test_a_job_dropped_while_it_is_advanced_ends_nothing(accepted, during):
    root, commit = accepted
    github = proposed(root, commit)
    github.meanwhile[during] = lambda: dropped(root)
    moved = backlog_land.advance(root, call=github)
    assert entry(root) == {}, "what was dropped is not written back"
    assert len(merges(github)) == (during == "pr merge") and ["merged" in line for line in moved] == [True] * len(merges(github))


@pytest.mark.parametrize("withdrawn", [lambda root: graded(root, "another-lead", "wrong"), retried, held],
                         ids=["graded lower", "retried", "held"])
def test_a_landing_withdrawn_while_its_checks_are_read_is_not_merged(accepted, lead, withdrawn):
    root, commit = accepted
    github = proposed(root, commit)
    github.meanwhile["pr checks"] = lambda: withdrawn(root)
    assert backlog_land.advance(root, call=github) == [] and merges(github) == []
    assert landing(root).get("state", "checks") == "checks", "nothing says it merged or failed"


@pytest.mark.parametrize(("during", "changed"), [("pr create", lambda root: graded(root, "another-lead", "wrong")),
                                                 ("lead-review", lambda root: graded(root, "another-lead", "wrong")),
                                                 ("lead-review", dropped)],
                         ids=["graded lower before the review", "graded lower during the review", "dropped during the review"])
def test_work_that_changes_while_it_is_proposed_gets_no_landing(accepted, during, changed):
    root, commit = accepted
    github = GitHub()
    github.head = commit
    github.meanwhile[during] = lambda: changed(root)
    with pytest.raises(ValueError, match="changed while"):
        backlog_land.propose(root, "junk-job", "a-lead", call=github)
    assert not entry(root).get("landing")
    assert len([words for words in github.asked if words[0] == sys.executable]) == (during == "lead-review"), "no review of withdrawn work"


@pytest.mark.parametrize("state", ["OPEN", "MERGED"])
def test_a_pull_request_retargeted_away_from_the_development_branch_is_not_merged(accepted, state):
    root, commit = accepted
    github = proposed(root, commit)
    github.base, github.state, github.merged = "main", state, "f" * 40 if state == "MERGED" else ""
    [moved] = backlog_land.advance(root, call=github)
    assert "targets main, not the development branch dev" in moved and landing(root)["state"] == "failed"
    assert merges(github) == [] and not [words for words in github.asked if words[0] == sys.executable and "primary_sync" in words[1]]


def test_a_second_leads_accept_neither_takes_the_work_over_nor_blocks_the_first(accepted):
    root, commit = accepted
    github = GitHub()
    github.head = commit
    told = graded(root, "another-lead", "correct")
    with pytest.raises(ValueError, match="the lead that accepted the work lands it"):
        backlog_land.propose(root, "junk-job", "another-lead", call=github)
    assert github.asked == [] and "accepted by a-lead" in told
    backlog_land.propose(root, "junk-job", "a-lead", call=github)
    [review] = [words for words in github.asked if words[0] == sys.executable]
    assert "Graded correct by a-lead: the file is gone" in review[-1], "the first lead's own grade is its review"


def test_another_lead_takes_an_accept_over_once_the_lead_that_gave_it_has_ended(accepted):
    root, commit = accepted
    github = GitHub()
    github.head = commit
    assert "accepted" in graded(root, "another-lead", "correct", gone={"a-lead"})
    assert "reviewed at" in backlog_land.propose(root, "junk-job", "another-lead", call=github)
