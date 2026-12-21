"""A device on an older build than its pool updates itself, with its leases held, and a pinned one is left alone."""

import subprocess
from pathlib import Path

import pytest

from poolhouse import build_update, caller, node_pool, runtime_store
from poolhouse.build_update import Steps

OLD, NEW = "a" * 40, "b" * 40
AUDIT: list = []


def member(seq, *, name="member", state="newer", fix="", me=False):
    return {"fingerprint": name * 20, "name": name, "status": "active", "self": me, "build": "b" * 7, "build_seq": seq,
            "build_state": state, "fix": fix, "wire": 1}


def pool(mine=5, *, theirs=9, wire_fix="", **leases):
    return {"build": {"build": OLD, "build_seq": mine, "wire": 1, "state": "catching up" if theirs > mine else "current"},
            "leases": {"held": 0, "queued": 0, "shards": 0, **leases},
            "members": [member(mine, name="me", state="self", me=True), member(theirs, fix=wire_fix)]}


class Calls:
    """Stub steps over a selection that the stubbed ensure moves, like the real one does."""

    def __init__(self, *, ensure_code=0, switches=True, clock=1000.0, origin=OLD, fetch_code=0):
        self.selected, self.log, self.clock = OLD, [], clock
        self.origin, self.fetch_code = origin, fetch_code
        self.ensure_code, self.switches = ensure_code, switches

    def steps(self):
        def fetch(checkout):
            self.log.append("fetch")
            return self.fetch_code, "Fast-forward" if not self.fetch_code else "could not fetch 0.3dev: offline"

        def ensure(checkout):
            self.log.append("ensure")
            if self.switches:
                self.selected = NEW
            return self.ensure_code, "built" if not self.ensure_code else "health check failed"

        def rollback(commit):
            self.log.append(f"rollback {commit[:1]}")
            self.selected = commit
            return 0, ""

        return Steps(fetch=fetch, head=lambda checkout: self.origin, published=lambda checkout: self.origin, contains=lambda *a: True, ensure=ensure, rollback=rollback, release=lambda: self.log.append("release") or {"ok": True, "version": "1.2"},
                     selected=lambda: self.selected, now=lambda: self.clock)


@pytest.fixture(autouse=True)
def _a_person_with_a_source_checkout(monkeypatch, tmp_path):
    for name in caller.AGENT_MARKERS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv(build_update.PIN_ENV, raising=False)
    monkeypatch.setattr(build_update, "checkout_of", lambda: tmp_path)
    monkeypatch.setattr(build_update.writer, "record", lambda *a, **k: AUDIT.append((a, k)) or True)
    AUDIT.clear()


def test_a_member_on_a_newer_build_makes_this_device_stale_and_an_older_one_does_not():
    assert build_update.newest(pool(5, theirs=9))["build_seq"] == 9
    assert build_update.newest(pool(9, theirs=5)) is None
    assert build_update.newest(pool(9, theirs=9)) is None


def test_the_update_runs_when_nothing_holds_a_lease_and_moves_the_selected_runtime():
    calls = Calls()
    result = build_update.update_once(pool=pool(), steps=calls.steps())
    assert result.action == "updated" and calls.log == ["fetch", "ensure"]
    assert [k["outcome"] for _, k in AUDIT] == ["updated"] and AUDIT[0][0] == ("runtime.update",)
    assert runtime_store.read_state()["update"]["fails"] == 0


@pytest.mark.parametrize(("held", "queued"), [(1, 0), (0, 1)])
def test_a_held_or_queued_lease_does_not_make_the_update_wait_because_it_survives_the_restart(held, queued):
    calls = Calls()
    assert build_update.update_once(pool=pool(held=held, queued=queued), steps=calls.steps()).action == "updated"
    assert calls.log == ["fetch", "ensure"]


def test_the_update_waits_while_a_test_shard_runs_here_for_another_device_and_runs_when_it_ended():
    calls = Calls()
    waiting = build_update.update_once(pool=pool(held=1, shards=1), steps=calls.steps())
    assert waiting.action == "waiting" and "shard" in waiting.detail and calls.log == []
    assert build_update.update_once(pool=pool(), steps=calls.steps()).action == "updated"
    assert calls.log == ["fetch", "ensure"]


def test_a_runtime_that_already_is_the_pools_build_is_not_recorded_as_a_failed_update(monkeypatch):
    calls = Calls(switches=False)
    monkeypatch.setattr(build_update, "count", lambda commit, checkout: 9)
    assert build_update.update_once(pool=pool(theirs=9), steps=calls.steps()).action == "updated"
    assert calls.selected == OLD and calls.log == ["fetch", "ensure"]


def test_a_failed_health_check_selects_the_previous_runtime_again_and_backs_off_before_trying_again():
    calls = Calls(ensure_code=1)
    failed = build_update.update_once(pool=pool(), steps=calls.steps())
    assert failed.action == "failed" and "health check failed" in failed.detail and "rolled back to aaaaaaa" in failed.detail
    assert calls.selected == OLD and calls.log == ["fetch", "ensure", "rollback a"]
    again = build_update.update_once(pool=pool(), steps=calls.steps())
    assert again.action == "waiting" and calls.log == ["fetch", "ensure", "rollback a"], "no retry inside the backoff"
    calls.clock += build_update.BACKOFF_S + 1
    calls.ensure_code = 0
    assert build_update.update_once(pool=pool(), steps=calls.steps()).action == "updated"


def test_the_backoff_doubles_with_each_failure_and_is_capped():
    calls = Calls(ensure_code=1)
    for fails in range(3):
        build_update.update_once(pool=pool(), steps=calls.steps())
        assert runtime_store.read_state()["update"]["next_at"] == calls.clock + build_update.BACKOFF_S * 2**fails
        calls.clock += build_update.BACKOFF_MAX_S
    assert min(build_update.BACKOFF_S * 2**20, build_update.BACKOFF_MAX_S) == build_update.BACKOFF_MAX_S


def test_a_build_that_does_not_become_the_selected_runtime_is_a_failure_not_a_success():
    calls = Calls(switches=False)
    assert build_update.update_once(pool=pool(), steps=calls.steps()).action == "failed"


def test_a_pinned_device_is_untouched_and_says_so(monkeypatch):
    monkeypatch.setenv(build_update.PIN_ENV, "1")
    calls = Calls()
    assert build_update.update_once(pool=pool(), steps=calls.steps()).action == "pinned" and calls.log == []
    shown = pool()
    shown["build"]["state"] = "pinned"
    assert "pinned" in node_pool.build_line(shown) and node_pool.build_findings(shown)[0].good
    monkeypatch.delenv(build_update.PIN_ENV)
    build_update.pin(True)
    assert build_update.update_once(pool=pool(), steps=calls.steps()).action == "pinned" and calls.log == []
    build_update.pin(False)
    assert build_update.update_once(pool=pool(), steps=calls.steps()).action == "updated"


def test_a_device_that_is_current_or_has_no_node_does_nothing():
    calls = Calls()
    assert build_update.update_once(pool=pool(9, theirs=9), steps=calls.steps()).action == "current"
    assert build_update.update_once(pool=pool(9, theirs=3), steps=calls.steps()).action == "current"
    assert calls.log == ["fetch", "fetch"]  # nothing is built: origin holds no newer commit than the selected runtime
    gone = build_update.update_once(Path("/no/such/state"), steps=calls.steps())
    assert gone.action == "no-node"
    assert gone.detail.startswith("no node answers (") and not gone.detail.startswith("no node answers ()"), f"the reason is not said: {gone.detail}"


def test_the_off_switch_turns_the_updater_off(monkeypatch):
    monkeypatch.setenv(build_update.OFF_ENV, "off")
    calls = Calls()
    assert build_update.update_once(pool=pool(), steps=calls.steps()).action == "off" and calls.log == []


def test_a_release_install_takes_the_signed_update_path(monkeypatch):
    monkeypatch.setattr(build_update, "checkout_of", lambda: None)
    calls = Calls()
    assert build_update.update_once(pool=pool(), steps=calls.steps()).action == "updated" and calls.log == ["release"]


def test_a_process_an_agent_started_runs_the_same_build_and_a_success_is_not_a_failure(monkeypatch):
    monkeypatch.setattr(build_update.caller, "marked", lambda *a: "CLAUDECODE")
    calls = Calls()
    done = build_update.update_once(pool=pool(), steps=calls.steps())
    assert done.action == "updated" and calls.log == ["fetch", "ensure"]
    assert runtime_store.read_state()["update"]["fails"] == 0 and runtime_store.read_state()["update"]["next_at"] == 0.0
    calls.selected = OLD
    calls.clock += build_update.DAY_S
    assert build_update.update_once(pool=pool(9, theirs=11), steps=calls.steps()).action == "updated"


def test_the_ensure_command_is_never_asked_to_run_in_the_background(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(build_update.caller, "marked", lambda *a: "CLAUDECODE")
    monkeypatch.setattr(build_update.subprocess, "run", lambda argv, **kw: seen.append(argv) or subprocess.CompletedProcess(argv, 0, "", ""))
    assert build_update.rebuild(tmp_path)[0] == 0
    assert seen[0][-3:] == ["--no-update", "--checkout", str(tmp_path)] and "--background" not in seen[0]


def test_the_same_failure_waits_in_doubling_steps_but_never_past_five_minutes_whatever_the_pool_advertises():
    calls = Calls(ensure_code=1)
    waits = []
    for seq in (9, 12, 15, 40, 90, 200, 500, 900):
        started = calls.clock
        assert build_update.update_once(pool=pool(theirs=seq), steps=calls.steps()).action == "failed"
        waits.append(runtime_store.read_state()["update"]["next_at"] - started)
        calls.clock = runtime_store.read_state()["update"]["next_at"] + 1
    assert waits[:4] == [15.0, 30.0, 60.0, 120.0] and max(waits) == build_update.BACKOFF_MAX_S == 300.0
    assert runtime_store.read_state()["update"]["fails"] == 8


def test_a_member_that_changes_its_number_gets_no_retry_inside_the_wait():
    calls = Calls(ensure_code=1)
    assert build_update.update_once(pool=pool(theirs=9), steps=calls.steps()).action == "failed"
    log = list(calls.log)
    assert build_update.update_once(pool=pool(theirs=10), steps=calls.steps()).action == "waiting" and calls.log == log


def test_a_different_failure_starts_the_wait_over_and_a_success_ends_it():
    calls = Calls(ensure_code=1)
    for _ in range(3):
        build_update.update_once(pool=pool(), steps=calls.steps())
        calls.clock = runtime_store.read_state()["update"]["next_at"] + 1
    assert runtime_store.read_state()["update"]["fails"] == 3
    steps = calls.steps()
    calls.selected = OLD
    other = build_update.Steps(fetch=lambda checkout: (1, "could not fetch dev: no route to host"), ensure=steps.ensure,
                               rollback=steps.rollback, release=steps.release, selected=steps.selected, now=steps.now)
    assert build_update.update_once(pool=pool(), steps=other).action == "failed"
    assert runtime_store.read_state()["update"]["fails"] == 1
    calls.clock = runtime_store.read_state()["update"]["next_at"] + 1
    calls.ensure_code = 0
    assert build_update.update_once(pool=pool(), steps=calls.steps()).action == "updated"
    assert runtime_store.read_state()["update"]["next_at"] == 0.0


def test_the_cause_of_a_failure_ignores_the_numbers_and_paths_that_differ_between_attempts():
    one = build_update._cause("ensure", "build failed: /tmp/poolhouse-runtime-ab12cd34/source exited 1 at 1792706168")
    two = build_update._cause("ensure", "build failed: /var/tmp/poolhouse-runtime-ff00aa11/source exited 2 at 1792709999")
    assert one == two and one != build_update._cause("fetch", "build failed: /tmp/x exited 1")


def test_an_incompatible_member_is_shown_with_the_exact_fix_in_status_doctor_and_members():
    fix = "run `poolhouse runtime ensure` on member"
    shown = pool(5, theirs=5, wire_fix=fix)
    shown["members"][1]["build_state"] = "needs update"
    shown["build"]["state"] = "needs update"
    assert any("needs update" in line and fix in line for line in node_pool.member_lines(shown))
    assert "NEEDS UPDATE" in node_pool.build_line(shown)
    rows = node_pool.build_findings(shown)
    assert [f.good for f in rows] == [False, False] and rows[1].note == fix
    assert fix in node_pool.render(shown, as_json=False)


def test_a_stale_device_is_reported_as_stale_by_the_doctor_and_current_is_not():
    assert "STALE" in node_pool.build_line(pool())
    assert node_pool.build_findings(pool())[0].good is False
    assert node_pool.build_findings(pool(9, theirs=9))[0].good is True


def _git(where, *words):
    return subprocess.run(["git", "-C", str(where), *words], capture_output=True, text=True, check=True).stdout.strip()


def _repos(tmp_path):
    origin, clone, other = tmp_path / "origin.git", tmp_path / "clone", tmp_path / "other"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "dev", str(origin)], check=True)
    for where in (clone, other):
        subprocess.run(["git", "clone", "-q", str(origin), str(where)], check=True, capture_output=True)
        _git(where, "config", "user.email", "t@example.com")
        _git(where, "config", "user.name", "t")
        _git(where, "checkout", "-q", "-B", "dev")
    (other / "a").write_text("1")
    _git(other, "add", "a")
    _git(other, "commit", "-q", "-m", "one")
    _git(other, "push", "-q", "origin", "dev")
    _git(clone, "fetch", "-q")
    _git(clone, "merge", "-q", "--ff-only", "origin/dev")
    return clone, other


def test_the_fast_forward_takes_new_commits_of_the_development_branch_from_the_origin(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_DEV_BRANCH", "dev")
    clone, other = _repos(tmp_path)
    (other / "b").write_text("2")
    _git(other, "add", "b")
    _git(other, "commit", "-q", "-m", "two")
    _git(other, "push", "-q", "origin", "dev")
    code, _ = build_update.fast_forward(clone)
    assert code == 0 and _git(clone, "rev-parse", "HEAD") == _git(other, "rev-parse", "HEAD")
    assert _git(clone, "rev-parse", "origin/dev") == _git(clone, "rev-parse", "HEAD")
    from poolhouse import runtime_deploy

    runtime_deploy.admit(clone, _git(clone, "rev-parse", "HEAD"))


def test_the_fast_forward_never_merges_a_diverged_checkout_or_leaves_the_development_branch(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_DEV_BRANCH", "dev")
    clone, other = _repos(tmp_path)
    (other / "b").write_text("2")
    _git(other, "add", "b")
    _git(other, "commit", "-q", "-m", "two")
    _git(other, "push", "-q", "origin", "dev")
    (clone / "c").write_text("local")
    _git(clone, "add", "c")
    _git(clone, "commit", "-q", "-m", "local")
    before = _git(clone, "rev-parse", "HEAD")
    code, _ = build_update.fast_forward(clone)
    assert code != 0 and _git(clone, "rev-parse", "HEAD") == before
    _git(clone, "checkout", "-q", "-b", "side")
    code, text = build_update.fast_forward(clone)
    assert code != 0 and "not the development branch" in text


def test_the_build_order_is_the_commit_count_and_is_remembered(tmp_path):
    clone, _ = _repos(tmp_path)
    head = _git(clone, "rev-parse", "HEAD")
    assert build_update.count(head, clone) == 1
    assert runtime_store.read_state()["seqs"] == {head: 1}
    assert build_update.count(head, None) == 0 and build_update.count("", clone) == 0


def test_an_update_runs_at_most_once_a_day_unless_a_person_asks():
    calls = Calls()
    assert build_update.update_once(pool=pool(), steps=calls.steps()).action == "updated"
    calls.selected, calls.clock = OLD, calls.clock + build_update.DAY_S - 60
    again = build_update.update_once(pool=pool(theirs=12), steps=calls.steps())
    assert again.action == "waiting" and "once a day" in again.detail and calls.log == ["fetch", "ensure"]
    assert build_update.update_once(pool=pool(theirs=12), steps=calls.steps(), now=True).action == "updated"
    calls.selected, calls.clock = OLD, calls.clock + build_update.DAY_S
    assert build_update.update_once(pool=pool(theirs=14), steps=calls.steps()).action == "updated"


def test_a_build_made_by_hand_counts_as_the_days_update():
    calls = Calls()
    runtime_store.write_state({"last_success": {"commit": OLD, "at": calls.clock - 60}})
    assert build_update.update_once(pool=pool(), steps=calls.steps()).action == "waiting" and calls.log == []


def test_the_daily_update_waits_for_an_idle_device_and_a_person_does_not():
    calls = Calls()
    waiting = build_update.update_once(pool=pool(working=1), steps=calls.steps())
    assert waiting.action == "waiting" and "idle" in waiting.detail and calls.log == []
    assert build_update.update_once(pool=pool(working=1), steps=calls.steps(), now=True).action == "updated"


@pytest.mark.parametrize(("theirs_wire", "action"), [(2, "updated"), (1, "waiting"), (0, "waiting")])
def test_only_a_member_on_a_newer_wire_version_makes_the_update_run_at_once(theirs_wire, action):
    calls = Calls()
    runtime_store.write_state({"last_success": {"commit": OLD, "at": calls.clock - 60}})
    shown = pool(working=1)
    shown["members"][1]["wire"] = theirs_wire
    assert build_update.update_once(pool=shown, steps=calls.steps()).action == action


@pytest.mark.parametrize(("mine", "theirs"), [(9, 9), (5, 9)])
def test_a_change_to_documentation_and_tests_alone_builds_nothing(mine, theirs):
    calls = Calls(origin=NEW)
    steps = calls.steps()
    result = build_update.update_once(pool=pool(mine, theirs=theirs), now=True,
                                      steps=build_update.Steps(**{**{f: getattr(steps, f) for f in ("fetch", "ensure", "rollback", "release", "selected", "head", "published", "contains", "now")},
                                                                  "unchanged": lambda *a: True}))
    assert result.action == "current" and "ensure" not in calls.log and AUDIT == []


def test_a_hostile_origin_address_or_branch_name_never_reaches_git(tmp_path, monkeypatch):
    clone, _ = _repos(tmp_path)
    marker = tmp_path / "ran"
    _git(clone, "config", "remote.origin.url", f"--upload-pack=touch {marker}")
    monkeypatch.setenv("POOLHOUSE_DEV_BRANCH", "dev")
    code, text = build_update.fast_forward(clone)
    assert code != 0 and "not an https or ssh git address" in text and not marker.exists()
    _git(clone, "config", "remote.origin.url", str(tmp_path / "origin.git"))
    monkeypatch.setenv("POOLHOUSE_DEV_BRANCH", "--upload-pack=x")
    code, text = build_update.fast_forward(clone)
    assert code != 0 and not marker.exists()


def test_a_hostile_build_id_is_never_passed_to_the_node_or_to_git(tmp_path, monkeypatch):
    clone, _ = _repos(tmp_path)
    monkeypatch.setattr(runtime_store, "selection", lambda root=None: {"commit": "--exec=touch x"})
    assert build_update.node_args() == []
    assert build_update.count("--output=" + str(tmp_path / "out"), clone) == 0 and not (tmp_path / "out").exists()
    monkeypatch.setattr(runtime_store, "selection", lambda root=None: {"commit": "c" * 40})
    monkeypatch.setattr(build_update, "count", lambda commit, checkout: 7)
    assert build_update.node_args() == ["--build-id", "c" * 40, "--build-seq", "7"]
    monkeypatch.setenv(build_update.PIN_ENV, "yes")
    assert build_update.node_args()[-1] == "--pinned"


def test_a_device_follows_origin_with_no_member_ahead_of_it(monkeypatch):
    monkeypatch.setattr(build_update, "count", lambda commit, checkout: 9 if commit == NEW else 5)
    calls = Calls(origin=NEW)
    result = build_update.update_once(pool=pool(9, theirs=9), steps=calls.steps())
    assert result.action == "updated" and calls.log == ["fetch", "fetch", "ensure"] and calls.selected == NEW


def test_a_failed_look_at_origin_is_a_failed_update_that_waits_before_it_is_tried_again():
    calls = Calls(fetch_code=1)
    assert build_update.update_once(pool=pool(9, theirs=9), steps=calls.steps()).action == "failed"
    assert build_update.update_once(pool=pool(9, theirs=9), steps=calls.steps()).action == "waiting" and calls.log == ["fetch"]
    assert runtime_store.read_state()["update"]["fails"] == 1


def _git(path, *words):
    return subprocess.run(["git", "-C", str(path), *words], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def clone(tmp_path, monkeypatch):
    """A checkout on a branch origin has since deleted, beside origin's development branch that moved on."""
    monkeypatch.delenv("POOLHOUSE_DEV_BRANCH", raising=False)
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "0.3dev", str(origin)], check=True, capture_output=True)
    checkout = tmp_path / "work"
    subprocess.run(["git", "clone", str(origin), str(checkout)], check=True, capture_output=True)
    for key, value in (("user.name", "t"), ("user.email", "t@example.invalid"), ("commit.gpgsign", "false")):
        _git(checkout, "config", key, value)
    (checkout / "a").write_text("1")
    _git(checkout, "add", "a")
    _git(checkout, "commit", "-m", "one")
    _git(checkout, "push", "origin", "0.3dev")
    _git(checkout, "switch", "-c", "fix/gone")
    (checkout / "a").write_text("2")
    _git(checkout, "commit", "-am", "two")
    _git(checkout, "push", "-u", "origin", "fix/gone")
    _git(checkout, "push", "origin", "fix/gone:0.3dev")  # merged into development
    _git(checkout, "push", "origin", "--delete", "fix/gone")
    return checkout


def test_a_checkout_on_a_merged_and_deleted_branch_returns_to_development_and_follows_it(clone):
    code, text = build_update.fast_forward(clone)
    assert code == 0, text
    assert _git(clone, "branch", "--show-current") == "0.3dev" and (clone / "a").read_text() == "2"


def test_a_checkout_with_unmerged_work_on_a_deleted_branch_stays_put_and_says_why(clone):
    (clone / "a").write_text("3")
    code, text = build_update.fast_forward(clone)
    assert code != 0 and "holds changes" in text and _git(clone, "branch", "--show-current") == "fix/gone"
    _git(clone, "commit", "-am", "three")
    code, text = build_update.fast_forward(clone)
    assert code != 0 and "lacks" in text and _git(clone, "branch", "--show-current") == "fix/gone"


def test_a_new_branch_that_was_never_pushed_stays_checked_out(clone):
    _git(clone, "switch", "-c", "feature/new-work", "origin/0.3dev", "--no-track")
    code, text = build_update.fast_forward(clone)
    assert code != 0 and _git(clone, "branch", "--show-current") == "feature/new-work", text


def test_returning_to_development_never_overwrites_an_ignored_file(clone, tmp_path):
    other = tmp_path / "other"
    subprocess.run(["git", "clone", str(tmp_path / "origin.git"), str(other)], check=True, capture_output=True)
    for key, value in (("user.name", "t"), ("user.email", "t@example.invalid"), ("commit.gpgsign", "false")):
        _git(other, "config", key, value)
    (other / "local").write_text("tracked")
    _git(other, "add", "local")
    _git(other, "commit", "-m", "tracks it")
    _git(other, "push", "origin", "0.3dev")
    (clone / ".git" / "info" / "exclude").write_text("local\n")
    (clone / "local").write_text("mine")
    code, _ = build_update.fast_forward(clone)
    assert code != 0 and (clone / "local").read_text() == "mine"


def test_a_feature_branch_is_not_built_with_no_member_ahead_of_it(monkeypatch):
    monkeypatch.setattr(build_update, "count", lambda commit, checkout: 9 if commit == NEW else 5)
    monkeypatch.setattr(build_update.devbranch, "development_branch", lambda checkout=None: "feat/unreviewed")
    calls = Calls(origin=NEW)
    build_update.update_once(pool=pool(9, theirs=9), steps=calls.steps())
    assert "ensure" not in calls.log
