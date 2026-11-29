"""Container failure evidence is copied before its owned runtime is removed."""
from pathlib import Path
from types import SimpleNamespace

import pytest
from testkit.container_launch import ContainerRun


def container(tmp_path):
    run = ContainerRun.__new__(ContainerRun)
    run.runtime, run.setup, run.runtime_image = "runtime", None, None
    run.preserve_runtime = False
    run.arguments = []
    run.bridge = run.bridge_process = None
    run.control = tmp_path / "control"
    run.control.mkdir()
    run.validate = lambda *args, **kwargs: None
    return run


def test_failed_container_copies_evidence_before_removal(tmp_path, monkeypatch):
    run = container(tmp_path)
    events = []
    def call(*args, **kwargs):
        events.append(args)
        if args[0] == "cp":
            (Path(args[2]) / "evidence").write_text("failure")
        return SimpleNamespace(stdout="")
    run.call = call
    monkeypatch.setattr("testkit.container_launch.tempfile.mkdtemp", lambda **kwargs: str(tmp_path / "retained"))
    (tmp_path / "retained").mkdir()
    run.retain_failure()
    run.close()
    assert (tmp_path / "retained" / "evidence").read_text() == "failure"
    assert [event[0] for event in events] == ["cp", "rm"]


def test_failed_copy_preserves_the_runtime(tmp_path, monkeypatch):
    run = container(tmp_path)
    events = []
    def call(*args, **kwargs):
        events.append(args)
        if args[0] == "cp":
            raise OSError("copy failed")
    run.call = call
    monkeypatch.setattr("testkit.container_launch.tempfile.mkdtemp", lambda **kwargs: str(tmp_path))
    with pytest.raises(OSError, match="copy failed"):
        run.retain_failure()
    run.close()
    assert [event[0] for event in events] == ["cp"]
    assert run.control.exists()


def test_explicit_guest_basetemp_preserves_its_container(tmp_path):
    run = container(tmp_path)
    run.arguments = ["--basetemp=/custom"]
    events = []
    run.call = lambda *args, **kwargs: events.append(args)
    run.retain_failure()
    run.close()
    assert events == []
    assert run.control.exists()
