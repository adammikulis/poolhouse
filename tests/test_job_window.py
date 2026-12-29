"""A job is sized by the window the model is served in, not by a number of its own: the most it may be estimated at is half of where the harness
compacts that window, and what the model is served in is read from its server, else from what the runner asks for."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from backlog_kit import project, spec

from poolhouse import backlog, backlog_keep


@pytest.fixture
def root(tmp_path):
    return project(tmp_path / "project")


def wrong(root, ident: str) -> str:
    return " | ".join(backlog.problems(root).get(ident, []))


def test_a_job_is_sized_from_what_it_reads_and_the_most_follows_the_window_the_model_is_served_in(root, monkeypatch):
    spec(root, "small-job")
    small = backlog.estimate(root, backlog.load(root)[0][0])
    (root / "junk.txt").write_text("x" * 400_000, encoding="utf-8")
    large = backlog.estimate(root, backlog.load(root)[0][0])
    monkeypatch.setattr(backlog, "served_window", lambda: 262_144)   # a model served in a small window: half of where the harness compacts it
    assert small.total < backlog.most(262_144) < large.total and large.reading > small.reading
    assert "too large for one session" in wrong(root, "small-job") and "262,144" in wrong(root, "small-job")
    monkeypatch.setattr(backlog, "served_window", lambda: 1_048_576)   # the window the runner serves the job model in: the same job fits
    assert large.total < backlog.most(1_048_576) and "small-job" not in backlog.problems(root), backlog.problems(root)
    (root / "junk.txt").write_text("x" * 2_000_000, encoding="utf-8")
    assert "too large for one session" in wrong(root, "small-job"), "past half of where the harness compacts, still"
    spec(root, "small-job", read='["junk.txt:1-1"]')
    assert backlog.compacts_at(1_048_576) < 1_048_576 and backlog.most(1_048_576) * 2 <= backlog.compacts_at(1_048_576)
    assert backlog.room(small) == max(65_536, 2 * small.total) and backlog.room(large) == 2 * large.total


def test_the_model_is_sized_by_its_real_served_window_else_by_the_one_the_runner_asks_for(monkeypatch):
    served = {8080: {"model": f"{backlog_keep.JOB_MODEL}-UD-Q6_K_XL.gguf", "context": 524_288, "parallel": 2},
              8081: {"model": "Other-8B.gguf", "context": 4_000_000, "parallel": 1}}
    monkeypatch.setattr(backlog_keep, "recorded_servers", lambda: served)
    monkeypatch.setattr(backlog_keep.admission, "live", lambda _entry: True)
    assert backlog_keep.window() == 262_144, "a slot of the live server of the job model, never another model's"
    monkeypatch.setattr(backlog_keep.admission, "live", lambda _entry: False)
    assert backlog_keep.window() == backlog_keep.JOB_SERVE["context"] // backlog_keep.JOB_SERVE["parallel"] == 1_048_576


def test_a_device_that_cannot_hold_the_owners_quant_is_asked_for_one_it_does(monkeypatch):
    """PLUMBING: the installed list and the fit are stand-ins; no model is read or served."""
    small = f"{backlog_keep.JOB_MODEL}-UD-IQ1_S.gguf"
    owners = str(backlog_keep.JOB_SERVE["model"])
    fits = {owners: SimpleNamespace(verdict="red", context=0), small: SimpleNamespace(verdict="yellow", context=600_000)}
    monkeypatch.setattr(backlog_keep.hub, "discover", lambda **_how: [])
    monkeypatch.setattr(backlog_keep.hub, "installed_find", lambda _name, _pool: [SimpleNamespace(filename=small, size_bytes=1)])
    monkeypatch.setattr(backlog_keep.hub, "located", lambda name: name)
    monkeypatch.setattr(backlog_keep.suggest, "largest_fit", lambda path: fits[path])
    monkeypatch.setattr(backlog_keep, "recorded_servers", dict)
    assert backlog_keep.shape() == {**backlog_keep.JOB_SERVE, "model": small, "context": 600_000}
    assert backlog_keep.window() == 600_000
    fits[small] = SimpleNamespace(verdict="red", context=0)
    assert backlog_keep.shape() is None
