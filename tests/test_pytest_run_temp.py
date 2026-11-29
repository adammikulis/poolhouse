"""Each supervised pytest uses only its own temporary retention tree."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("fail", [False, True])
def test_real_pytest_run_does_not_visit_shared_retention_and_keeps_failure_data(tmp_path, fail):
    shared = tmp_path / "shared"
    shared.mkdir()
    sentinel = shared / "pytest-of-user" / "garbage-old" / "data"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_text("another run")
    example = tmp_path / "test_example.py"
    example.write_text("import os\nfrom pathlib import Path\n"
                       "def test_example(tmp_path):\n"
                       "    Path(os.environ['RUN_ROOT_LOG']).write_text(os.environ['PYTEST_DEBUG_TEMPROOT'])\n"
                       "    (tmp_path / 'evidence').write_text('failure')\n"
                       f"    assert {not fail}\n")
    environment = {key: value for key, value in os.environ.items() if not key.startswith("DEV_TEST_")}
    environment.update(DEV_TEST_SLOTS_DIR=str(tmp_path / "slots"), DEV_TEST_BUDGET="1",
                       PYTEST_DEBUG_TEMPROOT=str(shared), PYTHONPATH=str(ROOT / "scripts"),
                       RUN_ROOT_LOG=str(tmp_path / "run-root"))
    command = [sys.executable, str(ROOT / "scripts" / "testslots.py"), "pytest", "--want", "1", "--",
               sys.executable, "-m", "pytest", "-q", "-n", "{workers}", "-p", "testslots_pytest",
               "-p", "no:cacheprovider", str(example)]
    result = subprocess.run(command, cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=120)
    assert result.returncode == int(fail), result.stdout + result.stderr
    assert sentinel.read_text() == "another run"
    root = Path((tmp_path / "run-root").read_text())
    assert root != shared
    if not fail:
        assert not root.exists()
        return
    assert "pytest temporary files retained at " in result.stderr
    location = result.stderr.split("pytest temporary files retained at ")[-1].splitlines()[0]
    assert Path(location) == root
    try:
        assert list(Path(location).rglob("evidence"))[0].read_text() == "failure"
    finally:
        shutil.rmtree(location)
