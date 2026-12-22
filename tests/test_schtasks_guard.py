"""No test changes the scheduled tasks of the machine it runs on (`tests/schtasks_guard.py`)."""

import subprocess

import pytest


@pytest.mark.parametrize("verb", ["/Delete", "/Create", "/End", "/Run"])
def test_a_test_cannot_have_schtasks_change_a_task(verb, request):
    with pytest.raises(PermissionError, match="scheduled tasks"):
        subprocess.run(["schtasks", verb, "/TN", "poolhouse-test-no-such-task"], capture_output=True, check=False)
    request.getfixturevalue("scheduled_tasks_unchanged").clear()    # this refusal is the one asked for
