"""A job is sized by the window the model is served in, not by a number of its own: the most it may be estimated at is half of where the harness
compacts that window, and what the model is served in is read from its server, else from what the runner asks for."""

from __future__ import annotations

import pytest
from cards_kit import card, project

from poolhouse import cards, cards_keep


@pytest.fixture
def root(tmp_path):
    return project(tmp_path / "project")


def wrong(root, ident: str) -> str:
    return " | ".join(cards.problems(root).get(ident, []))


def test_a_job_is_sized_from_what_it_reads_and_the_most_follows_the_window_the_model_is_served_in(root, monkeypatch):
    card(root, "small-card")
    small = cards.estimate(root, cards.load(root)[0][0])
    (root / "junk.txt").write_text("x" * 400_000, encoding="utf-8")
    large = cards.estimate(root, cards.load(root)[0][0])
    monkeypatch.setattr(cards, "served_window", lambda: 262_144)   # a model served in a small window: half of where the harness compacts it
    assert small.total < cards.most(262_144) < large.total and large.reading > small.reading
    assert "too large for one session" in wrong(root, "small-card") and "262,144" in wrong(root, "small-card")
    monkeypatch.setattr(cards, "served_window", lambda: 1_048_576)   # the window the runner serves the card model in: the same card fits
    assert large.total < cards.most(1_048_576) and "small-card" not in cards.problems(root), cards.problems(root)
    (root / "junk.txt").write_text("x" * 2_000_000, encoding="utf-8")
    assert "too large for one session" in wrong(root, "small-card"), "past half of where the harness compacts, still"
    card(root, "small-card", read='["junk.txt:1-1"]')
    assert cards.compacts_at(1_048_576) < 1_048_576 and cards.most(1_048_576) * 2 <= cards.compacts_at(1_048_576)
    assert cards.room(small) == max(65_536, 2 * small.total) and cards.room(large) == 2 * large.total


def test_the_model_is_sized_by_its_real_served_window_else_by_the_one_the_runner_asks_for(monkeypatch):
    served = {8080: {"model": f"{cards_keep.JOB_MODEL}-UD-Q6_K_XL.gguf", "context": 524_288, "parallel": 2},
              8081: {"model": "Other-8B.gguf", "context": 4_000_000, "parallel": 1}}
    monkeypatch.setattr(cards_keep, "recorded_servers", lambda: served)
    monkeypatch.setattr(cards_keep.admission, "live", lambda _entry: True)
    assert cards_keep.window() == 262_144, "a slot of the live server of the card model, never another model's"
    monkeypatch.setattr(cards_keep.admission, "live", lambda _entry: False)
    assert cards_keep.window() == cards_keep.JOB_SERVE["context"] // cards_keep.JOB_SERVE["parallel"] == 1_048_576
