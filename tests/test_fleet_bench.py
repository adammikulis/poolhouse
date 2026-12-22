"""The fleet side of ``python -m poolhouse.bench sweep --fleet``: real daemons on loopback, a bench
that is a small script rather than a model, and stores in ``tmp_path``.

Two fake daemons are two real ``Server``s running the real handler over a
real `JobRunner`; only three things are stood in for -- the memory a member may use, the
commit it runs, and the launch of ``python -m poolhouse.bench --detach``, which would load a model
and write under ``~/.poolhouse``. Nothing here reads that directory. Every name is invented.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from poolhouse import procscan
from poolhouse.bench.member_runs import gather, import_runs
from poolhouse.fleet.jobs import JobRunner
from poolhouse.fleet.measuring import (
    BenchHost,
    BenchRequest,
    Local,
    Refused,
    ended_badly,
    here,
    installed_commit,
    jobs_from,
    same_commit,
)
from poolhouse.fleet.remote import Member, MemberError
from poolhouse.fleet.sizing import estimate
from poolhouse.fleet.sweeps import (
    Handle,
    bench_export,
    dispatch,
    plan,
    submit_bench,
    wait,
)
from poolhouse.platform import process_group_kwargs
from tests.kit.fleet_bench import (
    COMMIT,
    G,
    a_job,
    kept_run,
    later,
    scripted_launch,
)
from tests.kit.ports import free_port
from tests.kit.waiting import wait_until

pytest_plugins = ["node_kit", "tests.kit.fleet_boxes"]


# -- what a member says about itself ---------------------------------------------------
def test_health_carries_room_commit_and_whether_it_is_measuring(boxes):
    roomy, small = boxes
    got = roomy.member.health()
    assert got["room_bytes"] == 96 * G
    assert got["bench_commit"] == COMMIT
    assert got["measuring"] is False
    assert small.member.health()["room_bytes"] == 24 * G


def test_the_installed_commit_names_this_checkout():
    """The pin: the sha of the checkout the package is imported from, dirty or not."""
    got = installed_commit()
    assert got, "this test runs from a checkout, so there is a sha"
    assert same_commit(got, got.split()[0])
    assert same_commit("ab12cd3 (dirty)", "ab12cd3")
    assert not same_commit("ab12cd3", "ff00ee1")
    assert not same_commit("", ""), "no answer is not the same answer"


# -- plan ----------------------------------------------------------------------------
def test_plan_puts_the_big_model_on_the_roomy_member_and_reports_what_fits_nowhere(boxes):
    roomy, small = boxes
    needs = {"big-27B.gguf": 60 * G, "tiny-2B.gguf": 4 * G, "huge-120B.gguf": 200 * G}
    said: list[str] = []

    got = plan(list(needs), [roomy.member, small.member], needs=needs, log=said.append)

    assert got[roomy.member] == ["big-27B.gguf"]
    assert got[small.member] == ["tiny-2B.gguf"], "the second model spreads, not stacks"
    assert [m for m, _ in got.unplaced] == ["huge-120B.gguf"]
    why = got.unplaced[0][1]
    assert "roomy: room 96.0G < 200.0G" in why and "small: room 24.0G < 200.0G" in why
    text = "\n".join(said)
    assert "planning 3 model(s) over 2 member(s)" in text
    assert "big-27B.gguf" in text and "-> roomy (room 96.0G)" in text
    assert "huge-120B.gguf" in text and "fits nowhere" in text


def test_plan_skips_a_busy_member_and_says_so(make_box):
    busy = make_box("taken", room=96 * G, busy=True)
    idle = make_box("free", room=24 * G)
    said: list[str] = []
    got = plan(["m.gguf", "n.gguf"], [busy.member, idle.member], needs={"m.gguf": 8 * G,
                                                                  "n.gguf": 50 * G},
               log=said.append)
    assert got[idle.member] == ["m.gguf"]
    assert got[busy.member] == []
    assert got.unplaced[0][0] == "n.gguf"
    assert "taken: busy" in got.unplaced[0][1]


def test_the_dispatcher_counts_as_a_member(tmp_path, boxes):
    roomy, small = boxes
    me = here(name="desk", home=tmp_path / "desk-bench")
    me.host.room = lambda: 128 * G
    got = plan(["big.gguf"], [roomy.member, small.member, me], needs={"big.gguf": 100 * G},
               log=lambda _line: None)
    assert got[me] == ["big.gguf"]
    me.host.runner.shutdown()


def test_a_model_of_unknown_size_goes_to_the_roomiest_idle_member(boxes):
    """Unknown is not enormous: the member's own preflight sizes it before the load."""
    roomy, small = boxes
    said: list[str] = []
    got = plan(["mystery.gguf"], [roomy.member, small.member], needs={"mystery.gguf": 0},
               log=said.append)
    assert got[roomy.member] == ["mystery.gguf"]
    assert "size unknown" in "\n".join(said)


def test_jobs_from_gives_each_member_only_its_serves(boxes):
    roomy, small = boxes
    planned = {roomy.member: ["big.gguf"], small.member: ["tiny.gguf"]}
    base = BenchRequest(argv=("sweep", "--short", "--shortlist", "8"), models=(), commit=COMMIT,
               kept_label="tuesday", needs={"big.gguf": 60 * G, "tiny.gguf": 4 * G},
               files={"--graph": "{}"})
    jobs = jobs_from(planned, base, drafts={"big.gguf": "auto"})
    assert jobs[roomy.member].argv == ("sweep", "--short", "--shortlist", "8",
                                     "--serve", "big.gguf", "--serve-draft", "auto")
    assert jobs[small.member].argv == ("sweep", "--short", "--shortlist", "8",
                                     "--serve", "tiny.gguf")
    assert jobs[small.member].needs == {"tiny.gguf": 4 * G}
    assert jobs[small.member].name == "bench:tuesday"
    assert jobs[small.member].files == jobs[roomy.member].files == {"--graph": "{}"}


@pytest.mark.parametrize("flag", ["--kept", "--detach", "--no-queue", "--graph",
                                  "--questions"])
def test_a_job_may_not_carry_what_the_member_owns(flag):
    with pytest.raises(ValueError, match=flag):
        BenchRequest(argv=("sweep", flag, "x"), models=("m",), commit=COMMIT)


# -- estimate ------------------------------------------------------------------------
def test_estimate_is_the_preflights_weights_and_kv_plus_the_head_and_the_allowance(tmp_path):
    from poolhouse.serve.preflight import RUNTIME_ALLOWANCE_BYTES
    from poolhouse.testing.fakes import FakePreflight

    weights = tmp_path / "invented-4B.gguf"
    weights.write_bytes(b"w" * 4096)
    head = tmp_path / "invented-4B.draft.gguf"
    head.write_bytes(b"h" * 512)
    fake = FakePreflight(weights_bytes=5 * G, kv_estimate_bytes=3 * G)

    got = estimate(str(weights), preflight=fake, binary="llama-server")

    assert got == 5 * G + 3 * G + 512 + RUNTIME_ALLOWANCE_BYTES
    assert str(fake.seen[0].draft) == str(head), "the head beside the weights is served"


def test_estimate_of_a_model_that_is_nowhere_is_unknown_not_enormous(tmp_path):
    assert estimate(str(tmp_path / "absent.gguf"), binary="llama-server") == 0


# -- refusals ------------------------------------------------------------------------
def test_a_daemon_refuses_a_mismatched_commit(boxes):
    roomy, _ = boxes
    with pytest.raises(Refused) as caught:
        submit_bench(roomy.member, a_job("m.gguf", commit="ff00ee1"))
    assert caught.value.kind == "commit"
    assert "roomy runs poolhouse ab12cd3, the dispatcher ff00ee1" in str(caught.value)
    # what the wire says: 409 with the reason and which refusal it was
    with pytest.raises(MemberError) as raw:
        roomy.member._json("POST", "/bench", a_job("m.gguf", commit="ff00ee1").public())
    assert "409" in str(raw.value) and '"refused": "commit"' in str(raw.value)


def test_a_dirty_tree_on_one_side_is_still_the_same_commit(boxes):
    roomy, _ = boxes
    got = submit_bench(roomy.member, a_job("m.gguf", commit=f"{COMMIT} (dirty)"))
    assert got["state"] == "preparing"


def test_a_daemon_refuses_while_its_measuring_lock_is_held(boxes):
    from poolhouse.lock import only_one

    roomy, _ = boxes
    with only_one(roomy.home / "measuring.lock"):
        assert roomy.member.health()["measuring"] is True
        with pytest.raises(Refused) as caught:
            submit_bench(roomy.member, a_job("m.gguf"))
    assert caught.value.kind == "lock"
    assert "measuring.lock is held by pid" in str(caught.value)
    assert roomy.member.health()["measuring"] is False


def test_a_daemon_refuses_a_second_job_while_its_own_is_running(boxes):
    roomy, _ = boxes
    first = submit_bench(roomy.member, a_job("m.gguf"))
    with pytest.raises(Refused) as caught:
        submit_bench(roomy.member, a_job("n.gguf"))
    assert caught.value.kind == "lock"
    assert first["id"] in str(caught.value)


def test_a_daemon_refuses_a_model_that_does_not_fit_its_room(boxes):
    _, small = boxes
    with pytest.raises(Refused) as caught:
        submit_bench(small.member, a_job("big.gguf", needs={"big.gguf": 60 * G}))
    assert caught.value.kind == "room"
    assert "big.gguf needs 60.0G and small may use 24.0G" in str(caught.value)
    assert small.host.launch.calls == [], "nothing was started"


def test_a_malformed_job_is_400_not_409(boxes):
    roomy, _ = boxes
    with pytest.raises(MemberError) as raw:
        roomy.member._json("POST", "/bench", {"argv": "sweep --kept x", "commit": COMMIT})
    assert "400" in str(raw.value) and "--kept" in str(raw.value)


# -- dispatch and wait ---------------------------------------------------------------
def test_dispatch_and_wait_see_done_and_the_job_is_listed_like_any_other(boxes):
    roomy, small = boxes
    jobs = {roomy.member: a_job("big.gguf"), small.member: a_job("tiny.gguf")}
    said: list[str] = []

    handles = dispatch(jobs, log=said.append)
    assert [h.state for h in handles] == ["preparing", "preparing"], "accepted at once"
    assert all(h.id and h.log for h in handles)
    assert wait_until(lambda: roomy.member.job(handles[0].id)["state"] == "running")
    assert roomy.member.health()["measuring"] is True
    assert roomy.member.health()["busy"] is True, "a measurement holds the GPU"
    listed = {j["id"]: j for j in roomy.member.jobs()}
    assert listed[handles[0].id]["name"] == "bench:sweep"
    assert listed[handles[0].id]["argv"][:4] == ["python", "-m", "poolhouse.bench", "sweep"]

    done = wait(handles, poll_s=0.1, timeout_s=20, log=said.append)

    assert [h.state for h in done] == ["done", "done"]
    assert roomy.member.health()["measuring"] is False
    text = "\n".join(said)
    assert "roomy: bench:sweep preparing (job" in text and "roomy: bench:sweep running\n" in text
    assert "roomy: bench:sweep done" in text and "small: bench:sweep done" in text
    assert "kept as bench:tried" in text, "the log tail is printed when a job ends"
    assert "kept as bench:tried" in roomy.member.log(handles[0].id)
    assert roomy.host.launch.calls == [["sweep", "--short", "--serve", "big.gguf"]]


def test_a_job_ships_its_graph_and_questions_and_the_member_reads_its_own_copy(boxes):
    roomy, _ = boxes
    job = BenchRequest(argv=("sweep", "--short", "--serve", "big.gguf"), models=("big.gguf",),
              commit=COMMIT, files={"--graph": '{"nodes": []}', "--questions": "q?\n"})
    assert BenchRequest.from_request(json.loads(json.dumps(job.public()))) == job
    with pytest.raises(ValueError, match="--store"):
        BenchRequest(argv=("sweep",), models=(), commit=COMMIT, files={"--store": "x"})

    (handle,) = dispatch({roomy.member: job}, log=lambda _l: None)

    assert wait_until(lambda: roomy.host.launch.calls)
    (line,) = roomy.host.launch.calls
    given = roomy.home / "given" / handle.id
    assert line == ["sweep", "--short", "--serve", "big.gguf",
                    "--graph", str(given / "graph.json"),
                    "--questions", str(given / "questions.jsonl")]
    assert (given / "graph.json").read_text() == '{"nodes": []}'
    assert (given / "questions.jsonl").read_text() == "q?\n"
    wait([handle], poll_s=0.1, timeout_s=20, log=lambda _l: None)
    assert wait_until(lambda: not given.exists(), what="removed once the job ends")


def test_a_member_nobody_answers_for_is_said_and_the_rest_go_on(boxes, tmp_path):
    roomy, _ = boxes
    gone = Member(f"http://127.0.0.1:{free_port()}", "no-token")
    said: list[str] = []

    placed = plan(["big.gguf"], [gone, roomy.member], needs={"big.gguf": 4 * G},
                  log=said.append)
    assert placed[roomy.member] == ["big.gguf"] and "did not answer" in "\n".join(said)

    handles = dispatch({gone: a_job("tiny.gguf"), roomy.member: a_job("big.gguf")},
                       log=said.append)
    assert handles[0].state == "refused" and handles[0].why.startswith("unreachable: ")
    assert handles[1].state == "preparing"
    wait(handles, poll_s=0.1, timeout_s=20, log=said.append)
    handles[0].id = "never-there"
    got = gather(handles, into=tmp_path / "home.ladybug", log=said.append)
    assert "could not export" in "\n".join(said) and list(got) == ["id-roomy"]


def test_a_bundle_answers_the_commit_it_was_built_from(tmp_path, monkeypatch):
    from poolhouse.fleet import measuring

    monkeypatch.setattr(measuring, "__file__", str(tmp_path / "measuring.py"))
    (tmp_path / measuring.BUILT_FROM).write_text("ab12cd3 (dirty)\n")
    assert installed_commit() == "ab12cd3 (dirty)"
    assert same_commit(installed_commit(), COMMIT)


class _VcsInstalled:
    """A distribution pip installed from a VCS URL, as PEP 610's direct_url.json records it."""

    def read_text(self, name):
        return json.dumps({"url": "https://example.invalid/poolhouse.git",
                           "vcs_info": {"vcs": "git", "commit_id": "9f2c1ab" + "0" * 33}}
                          ) if name == "direct_url.json" else None


def test_a_vcs_install_answers_the_commit_pip_recorded(tmp_path, monkeypatch):
    from poolhouse.fleet import measuring

    monkeypatch.setattr(measuring, "__file__", str(tmp_path / "measuring.py"))
    monkeypatch.setattr(measuring, "repo_root", lambda where: None)
    monkeypatch.setattr(measuring, "distribution", lambda name: _VcsInstalled())
    assert installed_commit() == "9f2c1ab"


def test_a_bench_runs_on_this_interpreter_unless_the_app_is_frozen(boxes, monkeypatch):
    from poolhouse.fleet.measuring import bench_python

    roomy, _ = boxes
    (handle,) = dispatch({roomy.member: a_job("big.gguf")}, log=lambda _l: None)
    assert roomy.host.launch.pythons == [Path(sys.executable)]
    wait([handle], poll_s=0.1, timeout_s=20, log=lambda _l: None)

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    with pytest.raises(RuntimeError, match="What this machine can train with"):
        bench_python(None)
    accepted = roomy.host.submit(a_job("big.gguf"))
    assert wait_until(lambda: roomy.runner.jobs[accepted.id].state == "failed")
    assert accepted.state == "preparing", "the answer is the job as accepted, whatever came after"
    said: list[str] = []
    (failed,) = wait(dispatch({roomy.member: a_job("big.gguf")}, log=said.append),
                     poll_s=0.1, timeout_s=20, log=said.append)
    assert failed.state == "failed"
    assert "error: roomy could not start python -m poolhouse.bench" in "\n".join(said)
    assert "Measuring" in "\n".join(said)


def _wheel(where: Path, name: str, version: str, extras: tuple[str, ...],
           modules: tuple[str, ...] = ()) -> Path:
    """A wheel named ``name`` at ``version`` holding an empty file at each of ``modules``."""
    import base64
    import hashlib
    import zipfile

    stem = name.replace("-", "_")
    info = f"{stem}-{version}.dist-info"
    files = {f"{info}/METADATA": "Metadata-Version: 2.1\n" f"Name: {name}\nVersion: {version}\n"
             + "".join(f"Provides-Extra: {e}\n" for e in extras),
             f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\n"
                              "Tag: py3-none-any\n",
             **dict.fromkeys(modules, "")}
    record = "".join(
        f"{path},sha256="
        f"{base64.urlsafe_b64encode(hashlib.sha256(text.encode()).digest()).rstrip(b'=').decode()}"
        f",{len(text.encode())}\n" for path, text in files.items()) + f"{info}/RECORD,,\n"
    made = where / f"{stem}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(made, "w") as out:
        for path, text in {**files, f"{info}/RECORD": record}.items():
            out.writestr(path, text)
    return made


@pytest.mark.slow
def test_a_frozen_member_installs_the_bench_after_accepting_the_job(boxes, tmp_path, monkeypatch):
    """The install runs after ``POST /bench`` has answered, so an install slower than the
    dispatcher's member timeout is ``preparing``, not an unreachable member."""
    from poolhouse.fleet import compute_artifact
    from poolhouse.fleet.environment import Environment
    from poolhouse.fleet.wheel_provenance import stamp

    roomy, _ = boxes
    environment = Environment(tmp_path / "managed")
    environment.create()
    # what `_measures` imports: the bench's store reader, and the store itself
    bundled = tmp_path / "bundle" / "wheels"
    bundled.mkdir(parents=True)
    base = _wheel(bundled, "poolhouse", "0.0.1", ("graph", "store", "serve", "hub"),
                  ("poolhouse/__init__.py", "ladybug.py"))
    source = tmp_path / 'compute-source'
    for prefix in compute_artifact.PREFIXES:
        path = source / 'src' / prefix / '__init__.py'
        path.parent.mkdir(parents=True)
        path.write_text('')
    for name in (*compute_artifact.EXTRA_FILES, 'poolhouse/bench/member_runs.py'):
        path = source / 'src' / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('')
    revision = 'c' * 40
    compute_artifact.build(source, base, revision)
    stamp(base, revision, tmp_path)
    manifest = compute_artifact.from_wheel(base)
    monkeypatch.setattr(compute_artifact, 'expected', lambda: manifest)
    real_pip = Environment.pip

    def slow_pip(self, args, **kw):
        time.sleep(4.0)
        return real_pip(self, args, **kw)

    monkeypatch.setattr(Environment, "pip", slow_pip)
    monkeypatch.delenv("POOLHOUSE_INSTALL_AT_NEED", raising=False)  # nothing comes from an index: the wheel declares no requirement
    monkeypatch.delenv("PYTHONPATH", raising=False)  # the managed interpreter must not import this checkout
    monkeypatch.setenv("PIP_NO_CACHE_DIR", "1")
    monkeypatch.setenv("PIP_DISABLE_PIP_VERSION_CHECK", "1")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "bundle"), raising=False)
    roomy.runner.environment = environment
    impatient = Member(roomy.member.base_url, roomy.member.token, timeout=2.0)
    said: list[str] = []
    began = time.monotonic()
    (handle,) = dispatch({impatient: a_job("big.gguf")}, log=said.append)
    assert handle.state == "preparing" and time.monotonic() - began < 2.0
    (done,) = wait([handle], poll_s=0.2, timeout_s=120, log=said.append)
    assert done.state == "done", "\n".join(said)
    assert time.monotonic() - began > 4.0, "the install was slower than the member timeout"
    assert roomy.host.launch.pythons == [environment.python]
    assert environment.installed().get("poolhouse") == "0.0.1"
    assert "unreachable" not in "\n".join(said)
    assert [ln.split()[-1] for ln in said if "bench:sweep" in ln][-2:] == ["running", "done"]


def test_an_export_reads_the_store_through_member_runs(tmp_path):
    from poolhouse.bench.member_runs import exported

    store = tmp_path / "runs.ladybug"
    kept_run(store, "kept-before", "2020-01-01T00:00:00")
    kept_run(store, "kept-over-another", "2026-09-02T10:00:00", invented=False)
    kept_run(store, "kept-after", "2026-09-02T11:00:00")
    since = "2026-09-02T00:00:00"
    flat = exported(store, since=since)
    assert [r["label"] for r in flat["runs"]] == ["kept-after"] and flat["skipped"] == 1
    assert "rows" not in flat["runs"][0]
    whole = exported(store, since=since, full=True, anyway=True)
    assert sorted(r["label"] for r in whole["runs"]) == ["kept-after", "kept-over-another"]
    assert all(r["rows"] for r in whole["runs"])
    said = subprocess.run([sys.executable, "-m", "poolhouse.bench.member_runs"],
                          input=json.dumps({"store": str(store), "since": since}),
                          capture_output=True, text=True, check=True).stdout
    assert json.loads(said) == flat


@pytest.mark.slow
def test_a_real_bench_that_refuses_its_only_model_is_failed_with_the_refusal(tmp_path):
    from poolhouse.testing.canned import canned_binary

    runner = JobRunner(tmp_path / "traind", tmp_path / "files")
    host = BenchHost(runner, home=tmp_path / "bench", name="lone")
    host.poll_s = 0.2
    binary = canned_binary(tmp_path)
    job = BenchRequest(argv=("sweep", "--serve", str(tmp_path / "absent.gguf"), "--plain-only",
                    "--no-smoke", "--store", "", "--binary", str(binary), "--context", "4096"),
              models=("absent.gguf",), commit=host.commit)
    try:
        (handle,) = dispatch({Local(host): job}, log=lambda _l: None)
        (done,) = wait([handle], poll_s=0.2, timeout_s=120, log=lambda _l: None)
        record = runner.jobs[handle.id]
        assert done.state == "failed", Path(record.log).read_text()
        assert "error: nothing measured: absent: preflight refused: FAIL  shards" in \
            Path(record.log).read_text()
    finally:
        runner.shutdown()


def test_a_bench_that_says_error_is_failed(make_box):
    box = make_box("shaky", room=96 * G, launch=scripted_launch(fails=True))
    said: list[str] = []
    handles = dispatch({box.member: a_job("m.gguf")}, log=said.append)
    done = wait(handles, poll_s=0.1, timeout_s=20, log=said.append)
    assert done[0].state == "failed"
    assert "error: boom" in "\n".join(said)
    assert box.member.job(handles[0].id)["returncode"] == 1


def test_a_refusal_is_a_handle_not_an_exception(boxes):
    roomy, small = boxes
    said: list[str] = []
    handles = dispatch({small.member: a_job("big.gguf", needs={"big.gguf": 60 * G}),
                        roomy.member: a_job("big.gguf", needs={"big.gguf": 60 * G})},
                       log=said.append)
    assert handles[0].state == "refused" and handles[0].why.startswith("room:")
    assert handles[1].state == "preparing"
    assert "small: refused (room)" in "\n".join(said)
    wait(handles, poll_s=0.1, timeout_s=20, log=said.append)


def test_stopping_a_bench_job_terminates_the_detached_pid(make_box):
    box = make_box("slow", room=96 * G, launch=scripted_launch(seconds=30))
    handle = dispatch({box.member: a_job("m.gguf")}, log=lambda _l: None)[0]
    pid = box.member.job(handle.id)["pid"]
    box.member.stop(handle.id)
    assert box.member.job(handle.id)["state"] == "stopped"
    assert wait_until(lambda: not procscan.alive(pid), timeout=10, what="the pid should be gone")
    time.sleep(0.3)
    assert box.member.job(handle.id)["state"] == "stopped", "the watcher must not unsettle it"


def test_a_job_stopped_while_preparing_stays_stopped_when_its_pid_arrives(tmp_path):
    from poolhouse.fleet.jobs import Live

    runner = JobRunner(tmp_path / "runner", slots=1)
    job = runner.hold(Live(id="j1", name="bench", argv=["python", "-m", "poolhouse.bench"],
                           cwd=str(tmp_path)))
    runner.stop(job.id)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                            **process_group_kwargs())
    try:
        job.pid = proc.pid
        runner.adopt(job)
        assert runner.jobs[job.id].state == "stopped"
        proc.wait(timeout=10)
        assert not procscan.alive(proc.pid)
    finally:
        proc.kill()
        proc.wait(timeout=10)
        runner.shutdown()


def test_the_log_tail_names_what_failed():
    from poolhouse.fleet.measuring import FAILED_MARKS

    assert ended_badly(Path("/nonexistent/log")) == "no log was written"
    assert all(isinstance(m, str) for m in FAILED_MARKS)


# -- gather --------------------------------------------------------------------------
def test_gather_imports_each_members_runs_with_host_set_and_skips_duplicates(boxes, tmp_path):
    from poolhouse.bench import runs

    roomy, small = boxes
    into = tmp_path / "home.ladybug"
    handles = dispatch({roomy.member: a_job("big.gguf"), small.member: a_job("tiny.gguf")},
                       log=lambda _l: None)
    # kept while the jobs ran: one each, and one before the job began, which stays there
    kept_run(roomy.store, "big-plain", later(30))
    kept_run(roomy.store, "big-old", "2020-01-01T00:00:00")
    kept_run(small.store, "tiny-plain", later(30))
    wait(handles, poll_s=0.1, timeout_s=20, log=lambda _l: None)
    said: list[str] = []

    got = gather(handles, into=into, log=said.append)

    assert sorted(got) == ["id-roomy", "id-small"]
    assert len(got["id-roomy"]) == 1 and len(got["id-small"]) == 1
    kept = {r["key"]: r for r in runs(into)}
    assert set(kept) == {*got["id-roomy"], *got["id-small"]}
    home = kept[got["id-roomy"][0]]
    assert home["label"] == "big-plain"
    assert home["server"]["host"] == "roomy"
    assert home["server"]["machine"] == "id-roomy"
    assert home["server"]["commit"] == COMMIT
    assert home["server"]["model"] == "invented-4B.gguf", "the member's server record survives"
    assert len(home["rows"]) == 4, "the whole run comes home, rows and all"
    assert got["id-roomy"][0].endswith("@roomy")
    assert "roomy: imported 1 run(s)" in "\n".join(said)

    again = gather(handles, into=into, log=said.append)
    assert again == {"id-roomy": [], "id-small": []}
    assert len(runs(into)) == 2, "nothing imported twice, nothing overwritten"
    assert "1 already there" in "\n".join(said)


def test_gather_brings_home_a_run_over_another_graph_and_export_here_still_holds_it(
        boxes, tmp_path):
    from poolhouse.bench import runs
    from poolhouse.bench.score import _exportable

    roomy, _ = boxes
    into = tmp_path / "home.ladybug"
    handles = dispatch({roomy.member: a_job("big.gguf")}, log=lambda _l: None)
    kept_run(roomy.store, "big-real", later(30), invented=False)
    kept_run(roomy.store, "big-plain", later(31))
    wait(handles, poll_s=0.1, timeout_s=20, log=lambda _l: None)

    got = gather(handles, into=into, log=lambda _l: None)

    back = {r["label"]: r for r in runs(into)}
    assert len(got["id-roomy"]) == 2 and set(back) == {"big-real", "big-plain"}
    assert back["big-real"]["server"]["graph"] == "someone-elses-graph"
    exported, held = _exportable(list(back.values()))
    assert [r["label"] for r in exported] == ["big-plain"] and held == 1


def test_a_member_that_kept_nothing_is_said_not_skipped_silently(boxes, tmp_path):
    roomy, _ = boxes
    handles = dispatch({roomy.member: a_job("big.gguf")}, log=lambda _l: None)
    wait(handles, poll_s=0.1, timeout_s=20, log=lambda _l: None)
    said: list[str] = []
    got = gather(handles, into=tmp_path / "home.ladybug", log=said.append)
    assert got == {"id-roomy": []}
    assert "roomy: kept no run since" in "\n".join(said)


def test_two_machines_of_one_name_gather_as_two_machines(tmp_path, make_box):
    from poolhouse.bench import runs
    from poolhouse.bench.score import machine_of

    made = [make_box("Mac", where=where, room=24 * G) for where in ("one", "two")]
    made[1].host.machine = "id-Mac-other"
    into = tmp_path / "home.ladybug"
    handles = dispatch({box.member: a_job("tiny.gguf") for box in made},
                       log=lambda _l: None)
    assert [h.host for h in handles] == ["Mac", "Mac"]
    assert [h.machine for h in handles] == ["id-Mac", "id-Mac-other"]
    at = later(30)
    for box in made:
        kept_run(box.store, "tiny-plain", at)
    wait(handles, poll_s=0.1, timeout_s=20, log=lambda _l: None)

    got = gather(handles, into=into, log=lambda _l: None)

    assert sorted(got) == ["id-Mac", "id-Mac-other"]
    assert all(len(keys) == 1 for keys in got.values()), got
    kept = runs(into)
    assert sorted(machine_of(r) for r in kept) == ["id-Mac", "id-Mac-other"]
    assert {r["server"]["host"] for r in kept} == {"Mac"}


def test_the_export_route_answers_the_flat_shape_show_export_writes(boxes):
    roomy, _ = boxes
    kept_run(roomy.store, "big-plain", "2026-09-02T10:00:00")
    flat = bench_export(roomy.member, since="2026-09-02T00:00:00", full=False)
    assert flat["host"] == "roomy" and flat["commit"] == COMMIT
    (one,) = flat["runs"]
    assert one["label"] == "big-plain" and one["questions"] == 4
    assert one["f1"] == 0.5 and "rows" not in one
    nothing = bench_export(roomy.member, since="2026-09-03T00:00:00", full=False)
    assert nothing["runs"] == []


def test_import_runs_by_hand_from_a_flat_export_file(tmp_path):
    """A member with no daemon: `python -m poolhouse.bench show --export` there, copy, import here."""
    from poolhouse.bench import derived, runs

    exported = tmp_path / "attic.json"
    exported.write_text(json.dumps([
        {"at": "2026-09-02T09:00:00", "label": "attic-plain", "questions": 20, "f1": 0.81,
         "recall": 0.9, "precision": 0.75, "lit_per_question": 2.4, "seconds": 300,
         "calls": 60, "read_tokens": 30000, "written_tokens": 4000, "draft_offered": 0,
         "draft_kept": 0, "speedup": None, "timed_out": 0, "context": 32768, "slots": 1,
         "cache_type": "", "reasoning_budget": None, "model": "invented-9B.gguf",
         "draft_model": "", "binary": "/b/llama", "load_s": 12.5, "resident_bytes": None,
         "kv_and_run_bytes": 3 * G, "mmapped": False, "sampling": {"temperature": 0.0},
         "finder": "vectors", "unread_named": 1, "concurrency": None},
    ]))
    into = tmp_path / "home.ladybug"

    keys = import_runs(exported, into, host="attic", commit="ab12cd3", log=lambda _l: None)

    (one,) = runs(into)
    assert keys == [one["key"]] and one["key"].startswith("bench:attic-plain:20260902T090000@attic")
    assert one["server"] == {"model": "invented-9B.gguf", "binary": "/b/llama",
                             "context": 32768, "slots": 1, "load_s": 12.5,
                             "kv_and_run_bytes": 3 * G, "sampling": {"temperature": 0.0},
                             "finder": "vectors", "host": "attic", "commit": "ab12cd3"}
    got = derived(one)
    assert got["right"] == 0.81 and got["seconds"] == 300 and got["paid_tokens"] == 34000
    assert got["questions"] == 20 and got["kv_bytes"] == 3 * G
    assert round(got["right_per_minute"], 3) == round(0.81 * 60 / 300, 3)
    assert one["totals"]["unread_named"] == 1

    assert import_runs(exported, into, host="attic", log=lambda _l: None) == []
    assert import_runs(exported, into, host="cellar", log=lambda _l: None) != [], \
        "the same run measured on another host is another run"


def test_import_runs_takes_the_json_text_and_the_answer_shape_too(tmp_path):
    from poolhouse.bench import runs

    into = tmp_path / "home.ladybug"
    text = json.dumps({"runs": [{"at": "2026-09-02T09:00:00", "label": "x", "questions": 2,
                                 "f1": 1.0, "seconds": 10}], "commit": "ff00ee1"})
    keys = import_runs(text, into, host="attic", log=lambda _l: None)
    assert len(keys) == 1
    assert runs(into)[0]["server"]["commit"] == "ff00ee1", "the answer's commit is taken"


# -- the dispatcher as a member, end to end --------------------------------------------
def test_a_local_member_goes_through_the_same_path(tmp_path):
    me = Local(name="desk", home=tmp_path / "desk")
    me.host.commit = COMMIT
    me.host.room = lambda: 64 * G
    me.host.launch = scripted_launch()
    me.host.poll_s = 0.1
    try:
        handles = dispatch({me: a_job("m.gguf")}, log=lambda _l: None)
        assert handles[0].state == "preparing"
        assert me.health()["measuring"] is True and me.health()["busy"] is True
        done = wait(handles, poll_s=0.1, timeout_s=20, log=lambda _l: None)
        assert done[0].state == "done"
        kept_run(me.host.home / "runs.ladybug", "m-plain", later(30))
        got = gather(handles, into=tmp_path / "home.ladybug", log=lambda _l: None)
        assert len(got[me.host.machine]) == 1
    finally:
        me.host.runner.shutdown()


def test_a_handle_with_no_job_has_nothing_to_gather(tmp_path):
    refused = Handle(member=None, job=a_job("m.gguf"), state="refused", why="room: no")
    assert gather([refused], into=tmp_path / "home.ladybug", log=lambda _l: None) == {}


def test_a_detached_bench_is_told_the_home_whose_lock_the_daemon_watches(tmp_path, monkeypatch):
    """A daemon rooted away from ``~/.poolhouse`` watches ``<root.parent>/bench``; the bench it
    launches must record there too, or the daemon holds a lock nobody takes."""
    from poolhouse.fleet import measuring as fb

    seen = {}

    def run(argv, **kw):
        seen["argv"], seen["env"] = argv, kw.get("env") or {}
        home = Path(seen["env"]["POOLHOUSE_BENCH_HOME"])
        home.mkdir(parents=True, exist_ok=True)
        (home / "measuring.json").write_text(json.dumps({"pid": 4242, "log": str(home / "x.log")}))
        return subprocess.CompletedProcess(argv, 0, "log: " + str(home / "x.log"), "")

    monkeypatch.setattr(fb.subprocess, "run", run)
    pid, log = fb.detach_bench(["run", "m.gguf"], tmp_path / "bench", Path("/env/bin/python"))
    assert pid == 4242 and log == tmp_path / "bench" / "x.log"
    assert seen["argv"][:5] == ["/env/bin/python", "-B", "-P", "-m", "poolhouse.bench"]
    assert seen["env"]["POOLHOUSE_BENCH_HOME"] == str(tmp_path / "bench")
    assert "PATH" in seen["env"]                     # the rest of the environment came along


def test_the_bench_home_moves_with_the_environment(tmp_path):
    """Read in a fresh interpreter: reloading the module in this one would mint a second
    `RunNotKept` class and break every later `pytest.raises` on the first (CI, 2026-09-02)."""

    env = {**os.environ, "POOLHOUSE_BENCH_HOME": str(tmp_path / "elsewhere")}
    said = subprocess.run([sys.executable, "-c",
                           "from poolhouse.bench import keep; print(keep.home_dir())"],
                          capture_output=True, text=True, env=env, check=True).stdout.strip()
    assert Path(said) == tmp_path / "elsewhere"
