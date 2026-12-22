"""The test runner of this checkout, behind `poolhouse test` (`poolhouse.test_cli`, which says what each word does and starts it)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import affected
import gaterun
import gatescope
import queue_doctor
import testapp
import testcommand
import testextras
import testhistory
import testkind
import testnode
import testphases
import testprelude
import testprocess
import testqueue
import testreuse_key
import testreuse_run
import testreuse_store
import testscope
import testsecrets
import testselectors
import testslots
import testslots_policy
import testslots_runner
import testtime

from poolhouse import sandbox, test_cli
from poolhouse.activity import reuse
from poolhouse.activity.gate import Run, read_counts, record_run
from poolhouse.board.jobs import Jobs
from poolhouse.devbranch import development_branch
from poolhouse.platform import quit_signals
from poolhouse.workspace import testboard, testruns

ROOT = Path(__file__).resolve().parent.parent


def tree_hash(root: Path) -> str:
    code = ('import sys; sys.path.insert(0, sys.argv[1]); '
            'from poolhouse.activity.gate import tree_hash; print(tree_hash(sys.argv[2]))')
    with tempfile.TemporaryDirectory(prefix='poolhouse-test-tree-') as directory:
        result = testprocess.run([sys.executable, '-I', '-c', code, str(Path(__file__).resolve().parent.parent / 'src'), str(root)],
                                 cwd=directory)
    return result.stdout.strip() if result.returncode == 0 else ''


BASE = development_branch(ROOT)
FAST = ["-m", "not slow and not heavy", *(f"--ignore=tests/{name}" for name in (
    "test_spec_decode.py", "test_spec_qwen4.py", "test_spec_qwen4_load.py", "test_spec_serve.py"))]
HEAVY_FILE = ROOT / "tests" / "heavy-modules.txt"
FULL: list[str] = []
TIER_FLAGS = {"fast": FAST, "full": FULL, "slow": ["--slow", "-m", "slow"], "all": ["--slow"], "quick": FULL}
FOREGROUND = ("quick", "fast", "full", "slow", "all", "gate")
BUSY_EXIT = 6
JOB_COMMANDS = ("submit", "status", "wait", "result", "stop", "subscribe", "_job")
NO_REUSE_COST = ("test: --no-reuse runs every named file again, including the ones with a stored pass, at the full cost of "
                 "their run and its fixed overhead; leave it off except to watch a mutated test fail (docs/test-execution.md)")
REUSE: dict = {"on": True, "session": None, "agent": {"id": "", "source": "none"}, "events": testboard.Events()}


def pytest_command(workers: int, *rest: str) -> list[str]:
    """The pytest invocation every tier shares."""
    return [sys.executable, "-m", "pytest", "-q", "-rfE", *testcommand.UNUSED_PLUGINS, "-n", str(workers), *rest]


def run(command: list[str], env: dict[str, str] | None = None, tier: str = "", *, artifact_output: bool = False) -> int:
    """Run pytest; named test files reuse earlier passes and a tier run refreshes the store; the gate stores nothing (gaterun)."""
    if env is not None or tier not in testreuse_run.TIERS:
        return launch(command, env, tier, artifact_output=artifact_output)
    files = testreuse_run.selectors(command, ROOT)
    reuse = REUSE["on"] and files is not None and tier != "gate"
    session = testreuse_run.Session(ROOT, command, files, reuse_store(), REUSE["events"])
    report = session.run(lambda shown: launch(shown, env, tier, artifact_output=artifact_output), lambda: tree_hash(ROOT),
                         reuse, record=tier != "gate")
    REUSE["report"] = report
    print("\n".join(report.lines()), flush=True)
    return report.status


def reused_files(command: list[str]) -> set[str]:
    """The named test files the reuse store would serve without running, for the run's estimate."""
    files = testreuse_run.selectors(command, ROOT)
    if not (REUSE["on"] and files):
        return set()
    session = testreuse_run.Session(ROOT, command, files, reuse_store())
    if session.narrow:
        return set()
    try:
        looks = {file: session.lookup(file) for file in files}
        return {file for file, look in looks.items()
                if not look.barred and session.store.hit(look.key, ROOT, session.closures)[0]}
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        note = f"the estimate could not read the reuse store ({type(error).__name__}: {str(error)[:120]})"
        print(f"test: reuse degraded: {note}", file=sys.stderr, flush=True)
        REUSE.setdefault("notes", []).append(note)
        return set()


def reuse_store() -> testreuse_store.Store:
    """This project's reuse store."""
    return testreuse_store.Store(reuse.reuse_base() / testruns.scope(ROOT))


def jobs_store() -> testkind.Jobs:
    """This project's background jobs."""
    return testkind.Jobs(testruns.scope(ROOT))


@dataclass
class OutputRecord:
    junit: Path
    artifacts: object = None
    strict: bool = False
    given: bool = False


def report_run(record: OutputRecord, text: str) -> None:
    if record.strict:
        record.artifacts.sinks["console.log"].write((text + "\n").encode())
    else:
        print(text, file=sys.stderr)


def confining(environment: dict[str, str]) -> bool:
    """Whether this run asks for the macOS Seatbelt confinement kernel."""
    return sys.platform == "darwin" and environment.get("DEV_TEST_CONFINE") == "1"


def launch(command: list[str], env: dict[str, str] | None = None, tier: str = "", *, artifact_output: bool = False) -> int:
    """Run pytest in the repository, without the shell's credentials, and record its local evidence artifacts."""
    environment = testsecrets.without_credentials(os.environ if env is None else env)
    environment.pop("DEV_TEST_ID", None)
    given = next((a.split("=", 1)[1] for a in command if a.startswith("--junitxml=")), "")
    artifacts = None
    if confining(environment):
        from testkit.kernel_outputs import ArtifactOutputs
        artifacts = ArtifactOutputs(environment, strict=artifact_output)
        junit = artifacts.directory / "junit.xml"
    elif given:
        junit = Path(given)
    else:
        if artifact_output:
            raise RuntimeError("test: private artifact output requires --confine on macOS")
        descriptor, name = tempfile.mkstemp(suffix=".xml")
        os.close(descriptor)
        junit = Path(name)
    try:
        if artifact_output:
            artifacts.announce()
        record = OutputRecord(junit, artifacts, artifact_output, bool(given) and artifacts is None)
        if artifact_output:
            with artifacts.redirect():
                try:
                    return execute_run(command, environment, tier, record)
                finally:
                    artifacts.observe()
        return execute_run(command, environment, tier, record)
    finally:
        if artifacts is not None:
            artifacts.close()


def brokered(shown: list[str], environment: dict[str, str]) -> int:
    """Put this checkout on the run's path and the runner's plugins on its command, and leave the worker count to the broker: the
    count that was asked for."""
    environment["PYTHONPATH"] = os.pathsep.join(
        (str(ROOT / "src"), str(ROOT / "scripts"), environment.get("PYTHONPATH", "")))
    index = shown.index("-n")
    want = int(shown[index + 1])
    shown[index + 1] = "{workers}"
    shown.extend(["-p", "testslots_pytest", "-p", "testdurations", "-p", "testagentenv_pytest", "-p", "testphases", "-p", "testinterrupt", "-p", "teststall"])
    return want


def judged(status: int, command: list[str], executed_tree: str, record: OutputRecord) -> int:
    """pytest's status, or 4 (said why) where it cannot stand: a node selector that matched nothing, a tree that moved under the run, or
    a pass with no junit result that shows one."""
    if status == 5 and any("::" in value for value in command):
        report_run(record, "test: the explicit node selector matched no tests")
        status = 4
    if tree_hash(ROOT) != executed_tree:
        moved = testprocess.run(["git", "status", "--short", "--untracked-files=all"], cwd=ROOT).stdout.split("\n")
        report_run(record, "test: source tree changed during the run; the result does not describe the tree "
                   "(changed now: " + ", ".join(line[3:] for line in moved[:5] if line) + ")")
        status = 4
    if status == 0 and "--collect-only" not in command:
        try:
            counts = read_counts(record.junit)
            if not sum(counts.values()) or counts["failed"] or counts["errors"]:
                raise ValueError("junit does not describe a passing run")
        except (OSError, ValueError):
            report_run(record, "test: the run produced no valid junit result")
            status = 4
    return status


def execute_run(command, environment, tier, record: OutputRecord):
    junit, artifacts, artifact_output = record.junit, record.artifacts, record.strict
    shown = list(command) if record.given else [*command, f"--junitxml={junit}"]
    if not artifact_output:
        print("+", " ".join(command), flush=True)
    want = brokered(shown, environment)
    phases_fd, phases_name = tempfile.mkstemp(suffix=".phases.json")
    os.close(phases_fd)
    phases_file = Path(phases_name)
    environment[testphases.PHASES_ENV] = phases_name
    order = testextras.learned_order(ROOT, environment, shown)
    if environment.get("DEV_TEST_REUSE_RECORD"):
        shown.extend(["-p", "testreuse_plugin"])
    executed_tree = tree_hash(ROOT)
    if not executed_tree:
        raise RuntimeError("test: source identity is unavailable before launch")
    began = time.monotonic()
    load = os.getloadavg()[0] if hasattr(os, "getloadavg") else 0.0
    failure = None
    try:
        status = (testslots_runner.run_artifact_pytest(shown, want, environment, artifacts) if artifact_output
                  else testslots_runner.run_pytest(shown, want, env=environment))
    except (OSError, RuntimeError, ValueError) as exc:
        status, failure = 4, exc
    if order:
        Path(order).unlink(missing_ok=True)
    collected_only = "--collect-only" in command   # a collection: it ends well when pytest does, and is evidence of no test
    status = judged(status, command, executed_tree, record)
    wall = time.monotonic() - began
    phases = testphases.read(phases_file)
    phases_file.unlink(missing_ok=True)
    if phases is not None:
        REUSE["phases"] = phases
        print(testphases.line(phases), flush=True)
    if testextras.on() and tier in ("full", "all") and not [a for a in command if a.startswith("tests/") or a == "-k"]:
        measured(command, junit, wall, load)
    kept = os.environ.get("DEV_TEST_ID")
    if kept and junit.is_file():
        shutil.copy(junit, jobs_store().path(kept) / f"junit-{time.time_ns()}.xml")
    if collected_only:
        print("test: collected only: no test ran and nothing is recorded as run", flush=True)
    else:
        save_evidence(Run(ROOT, tier, command, junit, status, wall, executed_tree), record)
    if failure is not None:
        raise failure
    return status


def save_evidence(result: Run, record: OutputRecord):
    if record.artifacts is None:
        descriptor, name = tempfile.mkstemp(suffix=".result.json")
        os.close(descriptor)
        artifact = Path(name)
    else:
        artifact = record.artifacts.directory / "evidence.result.json"
    if record.strict:
        record_run(result, artifact, destination=record.artifacts.sinks["evidence.result.json"],
                   boundary=record.artifacts.boundary())
        record.artifacts.validate()
    else:
        record_run(result, artifact)
        print(f"test: evidence {artifact}", flush=True)
        if not record.given:
            record.junit.unlink(missing_ok=True)


def measured(command: list[str], junit: Path, wall: float, load: float) -> None:
    """Remember this full run's time for ``poolhouse test ratchet``."""
    try:
        cpu, count = testtime.cpu_seconds(junit.read_text(encoding="utf-8"))
        workers = int(command[command.index("-n") + 1])
    except (OSError, ValueError, IndexError):
        return
    testtime.save(ROOT / testtime.LAST, testtime.Timing(wall, cpu, workers, count, load))


def capped(workers: int, most: int) -> int:
    """``workers`` limited to ``most``, where 0 means auto and stays auto below the cap."""
    return most if workers <= 0 else min(workers, most)


def clean(status: int) -> int:
    """A pytest exit status with "no tests were selected" counted as success."""
    return 0 if status == 5 else status


def not_placed(picked: affected.Selection) -> None:
    """Name each changed path no rule can place: the whole suite for it is CI's to run."""
    for path in picked.unmapped[:8]:
        print(f"quick: {path}: {picked.reasons.get(path, 'nothing says which tests it affects')}; CI runs the full suite")


def explain(base: str) -> int:
    """Print what ``quick`` would select against ``base`` and why. Nothing is run, built or queued."""
    try:
        changed, deleted = affected.changed_since(ROOT, base)
    except (RuntimeError, IndexError) as exc:
        print(f"quick: cannot diff against {base} ({exc}); nothing was run")
        return 2
    if not changed:
        print(f"quick: nothing differs from {base}; nothing was run")
        return 0
    picked = affected.select(ROOT, changed, deleted, base=base)
    not_placed(picked)
    narrowed(picked)
    for test in affected.runnable(ROOT, picked):
        print(f"quick: {test}  <- {'; '.join(sorted(set(picked.why.get(test, ['tree-wide guard'])))[:3])}")
    print(f"quick: quick would run {len(affected.runnable(ROOT, picked))} test file(s); nothing was run")
    return 0


def narrowed(picked: affected.Selection) -> None:
    """Say so when the change reaches more test files than one change may pick (`affected.bounded`)."""
    if note := affected.bounded(picked, set(picked.files) - picked.loose)[1]:
        print(f"quick: {note}")


def quick(args: argparse.Namespace, rest: list[str]) -> int:
    """Run the test files the import graph reaches from the change. The full suite is CI's: ``quick`` never widens to it."""
    try:
        changed, deleted = affected.changed_since(ROOT, args.base)
    except (RuntimeError, IndexError) as exc:
        print(f"quick: cannot diff against {args.base} ({exc}); name the test files to run")
        return 2
    if not changed:
        print(f"quick: nothing differs from {args.base}; running nothing")
        return 0
    picked = affected.select(ROOT, changed, deleted, base=args.base)
    not_placed(picked)
    narrowed(picked)
    direct = affected.runnable(ROOT, picked)
    if not direct:
        print("quick: the change reaches no test file; running nothing")
        return 0
    print(f"quick: running {len(direct)} test file(s) the change reaches")
    tier = ["--slow"] if args.slow else FULL
    return clean(run(pytest_command(capped(args.workers, len(direct)), *tier, *direct, *rest), tier="quick"))


def gate_steps(workers: int, rest: list[str]) -> list[tuple[str, list[str]]]:
    """The gate's steps, in order. Every step only reads the tree: a gate that rewrote a tracked file
    would dirty the worktree it is judging and make the result cache refuse to store the run."""
    return [
        ("budgets", [sys.executable, "scripts/budgets"]),
        ("redteam coverage", [sys.executable, "scripts/redteam_coverage.py", "--check"]),
        ("command reference", [sys.executable, "scripts/reference", "--check"]),
        ("structure tests", [*pytest_command(max(1, min(workers or 6, 6)), "--gate",
                                             "tests/test_layers.py", "tests/test_budgets.py",
                                             "tests/test_no_data_files.py", "tests/test_affected_scripts.py",
                                             "tests/test_budget_floors.py",
                                             "tests/test_budget_ratchet.py",
                                             "tests/test_redteam_automatic_floor.py",
                                             "tests/test_onboard_human.py",
                                             "tests/test_cli_reference.py", "tests/test_documented_env_vars.py",
                                             "tests/test_net_no_bypass.py", "tests/test_ci_runs_the_gate.py", *rest)]),
    ]


STALE_HINTS = {"command reference": "docs/commands.md is stale: run `scripts/reference --write` and commit it",
               "redteam coverage": "docs/redteam/coverage.json is stale: run `scripts/redteam_coverage.py --write` and commit it"}


def script_status(name: str, command: list[str]) -> int:
    """Run a check script and show its whole output as one block, so a lane running beside pytest does not interleave."""
    clean_env = {k: v for k, v in os.environ.items() if k not in ("DEV_TEST_REUSE_RECORD", "DEV_TEST_REUSE_ROOT")}
    done = testprocess.run(testslots_policy.lower_priority(command, testslots_policy.BACKGROUND), cwd=ROOT, env=clean_env)
    text = (done.stdout + done.stderr).rstrip()
    if text:
        print(f"gate: {name} output\n{text}", flush=True)
    return done.returncode


def gate_lanes(args: argparse.Namespace, named: list[tuple[str, list[str]]]) -> list[list[gaterun.Step]]:
    """The structure tests in the first lane (they need the main thread and the broker's slots) and the scripts beside them."""
    steps = []
    for name, command in named:
        if "pytest" in command:
            steps.append(gaterun.Step(name, lambda c=command: run(c, tier="gate", artifact_output=args.artifact_output)))
        else:
            steps.append(gaterun.Step(name, lambda n=name, c=command: script_status(n, c)))
    tests = [s for s in steps if s.name == "structure tests"]
    return [tests, [s for s in steps if s.name != "structure tests"]]


def gate(args: argparse.Namespace, rest: list[str]) -> int:
    """The structural checks a merge is gated on, run side by side, all of them reported."""
    reason = "" if args.full else gatescope.unreached(ROOT, args.base)
    if reason:
        print(f"gate: skipped: {reason}; `--full` runs it anyway")
        return 0
    if failed := build_node():
        return failed
    held = gaterun.Gate()
    named = gate_steps(args.workers, rest)
    outcomes = held.run(gate_lanes(args, named))
    order = [name for name, _ in named]
    failed = [o.name for o in sorted(outcomes, key=lambda o: order.index(o.name)) if o.status]
    for name in failed:
        if name in STALE_HINTS:
            print(f"gate: {STALE_HINTS[name]}")
    print("gate: " + ("every structural check passed" if not failed else "failed: " + ", ".join(failed)))
    return 1 if failed else 0


def heavy(over: float) -> int:
    """Rewrite the heavy-module list with every module whose recorded tests take ``over`` seconds."""
    totals: dict[str, float] = {}
    for node, entry in testhistory.load(testhistory.history_path(ROOT)).items():
        module = Path(node.split("::", 1)[0]).stem
        totals[module] = totals.get(module, 0.0) + testhistory.seconds(entry)
    names = sorted(f"{m}.py" for m, seconds in totals.items() if seconds >= over)
    head = HEAVY_FILE.read_text(encoding="utf-8").split("test_")[0]
    HEAVY_FILE.write_text(head + "\n".join(names) + "\n", encoding="utf-8")
    print(f"{len(names)} modules took {over:g} s or more; wrote {HEAVY_FILE.relative_to(ROOT)}")
    return 0


def show(job: str, status: dict, spec: dict) -> str:
    """One line describing a job."""
    ran = status.get("summary", {})
    counts = (f" ran {ran['ran']} reused {ran['reused']}" + (f" unstored {ran['unstored']}" if ran.get("unstored") else "")) if ran else ""
    return (f"{job}  {status.get('state', '?'):9}  {' '.join(spec.get('argv', []))[:60]}  "
            f"owner {spec.get('owner', {}).get('id') or '-'}{counts}"
            + (f"  exit {status['exit']}" if "exit" in status else ""))


def job_command(args: argparse.Namespace, rest: list[str], argv: list[str]) -> int:
    """submit, status, wait, result, stop and the detached runner."""
    jobs, me = jobs_store(), REUSE["agent"].get("id", "")
    try:
        if args.tier == "submit":
            inner = argv[argv.index("submit") + 1:]
            if not inner or inner[0] not in FOREGROUND:
                raise testkind.Refused(f"submit takes a tier: {', '.join(FOREGROUND)}")
            if inner[0] != "gate":
                testselectors.validate(rest[1:], ROOT)
            print(jobs.submit(inner, run_owner(), ROOT, {"task": args.task}))
            return 0
        if args.tier == "_job":
            return run_job(jobs, rest[0], args)
        if args.tier == "subscribe":
            return subscribe(args)
        if args.tier == "status" and not rest:
            print(testqueue.longest(testslots.status()["runs"], time.time()))
            for job in jobs.ids():
                print(show(job, jobs.state(job), jobs.spec(job)) + followers_note(jobs, job))
            return 0
        job = rest[0] if rest else ""
        if args.tier == "stop":
            print(jobs.stop(job, me))
            return 0
        status = jobs.wait(job, args.timeout, beats=True) if args.tier == "wait" else jobs.state(job)
        if not status:
            raise testkind.Refused(f"no job {job}")
        if args.tier == "result":
            print(json.dumps(jobs.result(job, ROOT), indent=2))
        else:
            print(show(job, status, jobs.spec(job)))
        return int(status.get("exit", 3)) if args.tier == "wait" and status.get("state") in testkind.TERMINAL else (
            3 if args.tier == "wait" else 0)
    except testkind.Busy as error:
        print(f"test: {error}", file=sys.stderr)
        return BUSY_EXIT
    except (testkind.Refused, ValueError, OSError) as error:
        print(f"test: {error}", file=sys.stderr)
        return 4


def subscribe(args: argparse.Namespace) -> int:
    """Follow a task through the board's own subscription: its watchers hear how a job attached to it ends."""
    session = REUSE["session"]
    if session is None:
        raise testkind.Refused("subscribe needs a workspace agent: run it as the identity the harness assigned")
    if not args.task:
        raise testkind.Refused("subscribe needs --task ID: a job is followed with `poolhouse test wait` or `result`")
    print(Jobs(session).subscribe(args.task))
    return 0


def run_job(jobs: testkind.Jobs, job: str, args: argparse.Namespace) -> int:
    """Run a recorded job in this detached process and record how it ended."""
    spec = jobs.spec(job)
    if refusal := testscope.tier_refusal(spec["argv"][0], spec["argv"][1:], ROOT):
        print(f"test: {refusal}", file=sys.stderr)
        jobs.finish(job, {"state": "failed", "exit": 4, "finished": time.time(), "detail": refusal})
        return 4
    if not jobs.mark_running(job, os.getpid()):
        print(f"test: job {job} had ended before its runner started; it is not run", file=sys.stderr)
        return 4
    for number in quit_signals():     # SIGTERM; Ctrl+Break (SIGBREAK) too on Windows, where a cancel arrives as that
        signal.signal(number, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    control = None
    cancellation = testslots.CHECK_CANCELLED.set(testkind.check_stopped)
    state, code = "failed", 1
    flags = ["--task", args.task] if args.task else []
    try:
        if jobs.read(job).get("state") == "stopping":
            raise KeyboardInterrupt
        control = jobs.watch_control(job)
        jobs.watch_follower(job)
        jobs.record_tree(job, tree_hash(ROOT))
        code = main([*spec["argv"], *flags])
        state = "done"
    except KeyboardInterrupt:
        state, code = "stopped", 130
    except SystemExit as stop:
        state, code = "done", stop.code if isinstance(stop.code, int) else 1
    finally:
        testslots.CHECK_CANCELLED.reset(cancellation)
        if control is not None:
            control.close()
        report = REUSE.get("report")
        status = {"state": state, "exit": code, "finished": time.time(),
                  **({"tree": tree_hash(ROOT)} if state == "done" and code == 0 else {}),
                  "queued_s": round(testslots_runner.QUEUED["seconds"], 1),
                  **(testphases.record(REUSE["phases"]) if REUSE.get("phases") else {}),
                  "summary": report.summary() if report else {}, **({"notes": REUSE["notes"]} if REUSE.get("notes") else {})}
        jobs.finish(job, status)
        REUSE["events"].job_done(job, spec, status)
    return code


def doctor_admits(verdict) -> None:
    """Record the estimate of this process's job for the queue doctor; a run that is no job of the store (an inline one) has none to record."""
    if verdict.estimate_s is not None and jobs_store().item(os.environ["DEV_TEST_ID"]) is not None:
        queue_doctor.admitted(jobs_store(), os.environ["DEV_TEST_ID"], verdict.estimate_s,
                              int(os.environ.get("DEV_TEST_ESTIMATE_WORKERS", "1")),
                              lambda text: print(text, file=sys.stderr, flush=True))


def run_owner() -> dict:
    """The workspace session or local process that started this run."""
    if REUSE["agent"].get("id"):
        return REUSE["agent"]
    pid = os.getpid()
    return {"id": "", "parent": "", "source": "local-process",
            "pid": pid, "started": testreuse_store.process_start(pid)}


def set_session(session, task: str) -> None:
    """Set the current run's workspace identity and notifications."""
    REUSE["session"] = session
    if session is None:
        REUSE["agent"] = {"id": "", "source": "none"}
        REUSE["events"] = testboard.Events()
        os.environ.pop("DEV_TEST_AGENT", None)
        return
    REUSE["agent"] = testboard.identity(session)
    REUSE["events"] = testboard.BoardEvents(session, (lambda: Jobs(session).watchers(task)) if task else None)
    os.environ["DEV_TEST_AGENT"] = json.dumps({**REUSE["agent"], "job": os.environ.get("DEV_TEST_ID", "")})


def follow(argv: list[str], args: argparse.Namespace) -> int:
    """Run a tier as a job and show its output until it ends; Ctrl-C, SIGTERM and SIGHUP cancel it and wait for it to end."""
    jobs = jobs_store()
    try:
        return jobs.follow(argv, run_owner(), ROOT, {"task": args.task, "key": join_key(jobs, argv)})
    except (testkind.Refused, OSError) as error:
        print(f"test: {error}", file=sys.stderr)
        return 4


def join_key(jobs: testkind.Jobs, argv: list[str]) -> dict:
    """What makes two runs one job: the same arguments and tree. The tree is hashed only when a live job has the same arguments."""
    tree = tree_hash(ROOT) if jobs.candidates(argv) else ""
    return {"argv": argv, "tree": tree or None}


def followers_note(jobs: testkind.Jobs, job: str) -> str:
    """`  followers N` for a live job that more than one process is following, else an empty string."""
    count = len(jobs.followers(job)) if jobs.state(job).get("state") in ("queued", "running") else 0
    return f"  followers {count}" if count > 1 else ""


def build_node(files: list[str] | None = None) -> int:
    """Build the node binary the tests start, before anything is stamped, and name it for pytest; 4 when it cannot be built.

    A selection of named files that cannot start a node builds nothing and asks cargo nothing.
    """
    try:
        if testapp.needed(ROOT, files, testreuse_key.import_facts(reuse_store().folder)):
            os.environ[testapp.ENV] = str(testapp.ensure(ROOT, admit=lambda: testslots.lease(testnode.build_jobs(), 1, label="app test build"),
                                                       say=lambda text: print(text, file=sys.stderr, flush=True)))
    except (testnode.BuildError, OSError, ValueError) as error:
        print(f"test: {error}", file=sys.stderr)
        return 4
    if files and not testnode.needed(ROOT, files, testreuse_key.import_facts(reuse_store().folder)):
        return 0
    try:
        os.environ[testnode.ENV] = str(testnode.ensure(ROOT, admit=lambda: testslots.lease(testnode.build_jobs(), 1, label="node build"),
                                                       say=lambda text: print(text, file=sys.stderr, flush=True)))
    except testnode.BuildError as error:
        print(f"test: {error}", file=sys.stderr)
        if not sandbox.confined():
            return 4
        os.environ[testnode.UNBUILT] = "the node binary cannot be built in a coding sandbox, which has no Rust toolchain of the account and no network"
        print(f"test: {os.environ[testnode.UNBUILT]}: the tests that start one are skipped", file=sys.stderr)
    return 0


def tier_parser() -> argparse.ArgumentParser:
    """The words and options of a run."""
    parser = argparse.ArgumentParser(prog="poolhouse test", description=test_cli.USAGE,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("tier", choices=[*FOREGROUND, "heavy", "ratchet", *JOB_COMMANDS])
    parser.add_argument("--update", action="store_true", help="ratchet: record a lower time")
    parser.add_argument("--allow-increase", action="store_true",
                        help="ratchet --update: record a higher time (refused for an agent)")
    parser.add_argument("--over", type=float, default=12.0, help="heavy: seconds per module")
    parser.add_argument("-n", "--workers", type=int, default=0,
                        help="xdist worker ceiling (default: 0 = automatic pool up to what the broker grants); -n 1 runs sequentially")
    parser.add_argument("--background", action="store_true",
                        help="admit this run as background: interactive runs go first and it runs at lower CPU priority")
    parser.add_argument("--no-reuse", action="store_true",
                        help="execute every named test file again, stored pass or not; only for watching a mutated test fail")
    parser.add_argument("--timeout", type=float, default=3600.0, help="wait: seconds to wait")
    parser.add_argument("--task", default="", help="submit/tier runs: the task whose watchers hear how the job ends; subscribe: the task to follow")
    parser.add_argument("--base", default=BASE, help="branch quick diffs against")
    parser.add_argument("--slow", action="store_true", help="quick: include slow tests")
    parser.add_argument("--full", action="store_true", help="gate: run every check even when the diff reaches none")
    parser.add_argument("--explain", action="store_true", help="quick: say what it would run and why, and run nothing")
    parser.add_argument("--on", default="", help="run the tier on this pool device (a name or fingerprint), or `all` of them")
    parser.add_argument("--split", action="store_true", help="--on: divide the test files between this machine and the devices")
    parser.add_argument("--artifact-output", action="store_true", help="macOS with --confine: keep test output in private inert artifacts")
    parser.add_argument("--confine", action="store_true", help="macOS: run pytest under the Seatbelt confinement kernel")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Parse the tier and run it."""
    argv = sys.argv[1:] if argv is None else argv
    parser = tier_parser()
    args, rest = parser.parse_known_args(argv)
    if args.tier == "quick" and args.explain:
        return explain(args.base)
    rest = testselectors.relative(rest, ROOT)           # one spelling of a test file for the store, the node build and the junit file
    REUSE["on"] = not args.no_reuse and "--collect-only" not in rest
    if args.no_reuse and not os.environ.get("DEV_TEST_ID"):
        print(NO_REUSE_COST, file=sys.stderr, flush=True)
    set_session(testboard.acting(), args.task)
    if not os.environ.get("DEV_TEST_ID"):
        queue_doctor.check(ROOT, say=lambda text: print(text, file=sys.stderr, flush=True))
    if args.on:
        if refusal := testscope.tier_refusal(args.tier, rest, ROOT):
            print(f"test: {refusal}", file=sys.stderr)
            return 4
        from testkit import on_device
        return on_device.main(args, rest, ROOT, lambda tier, file: pytest_command(1, *TIER_FLAGS[tier], file), REUSE["on"])
    if args.confine:
        os.environ["DEV_TEST_CONFINE"] = "1"
    if args.artifact_output and args.tier not in ("gate", "all"):
        parser.error("--artifact-output supports only reviewed gate or explicit all-tier selectors")
    if args.tier in JOB_COMMANDS:
        return job_command(args, rest, argv)
    if args.tier == "heavy":
        return heavy(args.over)
    if args.tier == "ratchet":
        if args.allow_increase and os.environ.get("CLAUDECODE"):
            print("ratchet: --allow-increase is refused when CLAUDECODE is set; the owner raises it")
            return 1
        return testtime.check(ROOT, args.update, args.allow_increase)
    if args.tier != "gate" and not os.environ.get("DEV_TEST_ID"):
        try:
            testselectors.validate(rest, ROOT)
        except (ValueError, OSError) as error:
            print(f"test: {error}", file=sys.stderr)
            return 4
    if not os.environ.get("DEV_TEST_ID"):
        return follow(argv, args)
    command = pytest_command(args.workers, *TIER_FLAGS.get(args.tier, []), *rest)
    doctor_admits(testprelude.begin(args, rest, ROOT, reused_files(command)))
    if args.tier != "gate" and (failed := build_node(testselectors.native_files(rest, ROOT))):
        return failed
    if args.tier == "quick":
        return quick(args, rest)
    if args.tier == "gate":
        return gate(args, rest)
    return run(pytest_command(args.workers, *TIER_FLAGS[args.tier], *rest), tier=args.tier, artifact_output=args.artifact_output)
