"""Everything a test run starts runs at low CPU priority, and a cargo build takes no more jobs than the permits it holds."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"

PROBE = ("import json, os, subprocess, sys, psutil\n"
         "inner = 'import psutil; print(int(psutil.Process().nice()))'\n"
         "seen = {'child': int(psutil.Process().nice()), 'grandchild': int(subprocess.check_output([sys.executable, '-c', inner])),\n"
         "        'jobs': os.environ.get('CARGO_BUILD_JOBS'), 'workers': os.environ.get('DEV_TEST_WORKERS')}\n"
         "open(sys.argv[1], 'w').write(json.dumps(seen))\n")

STARTS = r'''
import json, os, subprocess, sys
sys.path.insert(0, sys.argv[1])
import psutil, testslots_policy
entry, probe, out = sys.argv[2], sys.argv[3], sys.argv[4]
if sys.platform == "win32":
    psutil.Process().nice(psutil.NORMAL_PRIORITY_CLASS)    # Windows lets a process raise itself back to normal
    expected = int(psutil.BELOW_NORMAL_PRIORITY_CLASS)
else:
    # POSIX does not, and this test already runs inside a lowered run: ask for a level below the one it has.
    testslots_policy.LOW_NICE = expected = min(os.getpriority(os.PRIO_PROCESS, 0) + 5, 19)
command = [sys.executable, "-c", probe, out]
if entry == "poolhouse test":
    import testrun
    status = testrun.main(["status"])
    subprocess.run(command, check=True)
else:
    import testslots
    status = testslots.main([entry, "--", *command])
print(json.dumps(expected))
sys.exit(status)
'''


def _env(tmp_path, **extra):
    dropped = {"DEV_TEST_REMOTE_LEASE", "DEV_TEST_LEASE", "DEV_TEST_CLASS", "DEV_TEST_ESTIMATE_S", "DEV_TEST_HISTORY", "DEV_TEST_ID",
               "DEV_TEST_AGENT", "CARGO_BUILD_JOBS"}
    inherited = {k: v for k, v in os.environ.items() if k not in dropped}
    return {**inherited, "DEV_TEST_SLOTS_DIR": str(tmp_path / "slots"), "DEV_TEST_BUDGET": "4", "DEV_TEST_WAIT_S": "60", **extra}


def _started(tmp_path, entry, **extra):
    out = tmp_path / "seen.json"
    done = subprocess.run([sys.executable, "-c", STARTS, str(SCRIPTS), entry, PROBE, str(out)], env=_env(tmp_path, **extra),
                          capture_output=True, text=True, timeout=90, cwd=ROOT)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout.splitlines()[-1]), json.loads(out.read_text())


@pytest.mark.parametrize("entry", ["poolhouse test", "pytest", "run"])
def test_the_child_and_grandchild_of_a_started_run_have_low_cpu_priority(tmp_path, entry):
    expected, seen = _started(tmp_path, entry)
    assert (seen["child"], seen["grandchild"]) == (expected, expected), seen


def test_a_build_inside_a_test_permit_gets_one_job(tmp_path):
    _, seen = _started(tmp_path, "pytest")
    assert seen["jobs"] == "1", seen


def test_a_command_holding_permits_gets_that_many_build_jobs(tmp_path):
    _, seen = _started(tmp_path, "run")
    assert seen["jobs"] == seen["workers"] and int(seen["workers"]) >= 1, seen


def test_the_native_test_build_keeps_the_job_count_of_its_permit(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import testnode
    import testunits

    monkeypatch.setenv("CARGO_BUILD_JOBS", "1")
    monkeypatch.setattr(testnode.os, "cpu_count", lambda: 16)
    monkeypatch.setattr(testnode, "fetch", lambda *_: None)
    seen = {}

    def execute(argv, work, environment):
        seen.update(environment)
        return ""

    testunits.build("cargo", tmp_path, [], execute, {})
    assert seen["CARGO_BUILD_JOBS"] == "1"
