"""The candidate runtime's isolation check names its own folder with the platform's separator."""

from __future__ import annotations

from poolhouse.fleet import runtime_wheel


def test_the_isolation_check_does_not_hard_code_a_forward_slash() -> None:
    # On Windows a module inside the frozen wheel has a path like <wheel>\poolhouse\x.py, which a '/poolhouse/' prefix never matches,
    # so every build failed with "Candidate imported caller code" before it began.
    assert "'/poolhouse/'" not in runtime_wheel.CANDIDATE
    assert "os.sep+'poolhouse'+os.sep" in runtime_wheel.CANDIDATE
    compile(runtime_wheel.CANDIDATE, "<candidate>", "exec")
