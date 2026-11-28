"""What keeps the card runner going with no session open: the device's host starts a runner that is wanted and not running, the runner tells
each live lead once what waits for one, and remembers the shape of the card model's server to ask the broker for. The board here is the
`Board` below, a record of who is live and what was posted; no node, model or broker is reached."""

from __future__ import annotations

import types
from pathlib import Path

from cards_kit import card, committed, git, project
from test_cards_run import release

from poolhouse import cards_keep, cards_ledger, jobs
from poolhouse.cli import daemon as daemon_cli


class Board:
    def __init__(self) -> None:
        self.name = "the-runner"
        self.live = [self.agent("lead-one"), self.agent("the-runner", harness=cards_keep.HARNESS), self.agent("a-helper", parent="lead-one")]
        self.posts: list[tuple[str, str]] = []

    @staticmethod
    def agent(name: str, *, parent: str = "", harness: str = "claude-code") -> types.SimpleNamespace:
        return types.SimpleNamespace(name=name, parent=parent, harness=harness, retired=False)

    def agents(self) -> list[types.SimpleNamespace]:
        return self.live

    def post(self, to: str, _kind: str, body: str, subject: str = "") -> dict:
        self.posts.append((to, body))
        return {"seq": len(self.posts), "subject": subject}


def test_each_live_lead_is_told_once_and_a_lead_that_comes_later_is_told_what_still_waits():
    board = Board()
    teller = cards_keep.Teller(lambda: board)
    assert teller.tell({"one": "review branch delegate/run-1"}) == ["lead-one"]
    assert teller.tell({"one": "review branch delegate/run-1"}) == [], "told once"
    board.live.append(board.agent("lead-two"))
    assert teller.tell({"one": "review branch delegate/run-1"}) == ["lead-two"]
    assert [to for to, _body in board.posts] == ["lead-one", "lead-two"], "never the runner's own session or a subagent"
    assert board.posts[0][1].startswith("[from the card runner]")


def test_a_low_queue_is_news_until_more_cards_come():
    listing = {"cards": [{"id": "junk-card", "state": "ready"}], "held": ""}
    assert any("queue is low" in line for line in cards_keep.notices(listing, []).values())
    many = {"cards": [{"id": f"card-{n}", "state": "ready"} for n in range(5)], "held": ""}
    assert list(cards_keep.notices(many, ["a need"]).values()) == ["a need"]


def test_the_shape_of_the_card_models_server_is_kept_for_the_runner_to_ask_for():
    assert cards_keep.served_shape() == {}
    cards_keep.served_shape({"model": "Flash.gguf", "context": 262_144, "parallel": 1, "port": 8080})
    assert cards_keep.served_shape() == {"model": "Flash.gguf", "context": 262_144, "parallel": 1}


def test_the_devices_host_starts_a_runner_that_is_wanted_and_not_running(tmp_path, monkeypatch):
    root = project(tmp_path / "project")
    card(root, "junk-card")
    started: list[Path] = []
    assert cards_keep.wanted() is None, "nothing released"
    release(root)
    assert cards_keep.wanted() == (root.resolve(), "released")
    monkeypatch.setattr(jobs, "alive", lambda _kind, home: 0)
    cards_keep.keep(start=started.append, every=0.0, rounds=1).join(10)
    assert started == [root.resolve()]
    monkeypatch.setattr(jobs, "alive", lambda _kind, home: 4242)
    cards_keep.keep(start=started.append, every=0.0, rounds=1).join(10)
    assert started == [root.resolve()], "one runner a device"
    cards_ledger.edit(root, lambda ledger: ledger.update(hold="a lead held it"))
    assert cards_keep.wanted() is None, "held by a lead, it waits for the next release"


def test_the_code_a_runner_from_a_checkout_runs_is_its_commit_a_packed_ref_too(tmp_path, monkeypatch):
    source = project(tmp_path / "source")
    made = committed(source)
    git(source, "pack-refs", "--all")
    monkeypatch.setattr(cards_keep.paths, "source_checkout", lambda: source)
    assert cards_keep.code() == f"source {made}"


def test_the_device_daemon_command_hands_the_card_keeper_to_the_host(monkeypatch):
    given: dict = {}
    monkeypatch.setattr(daemon_cli.runtime, "forward", lambda *_a: False)
    monkeypatch.setattr(daemon_cli.daemon, "run", lambda argv, **more: given.update(more) or 0)
    assert daemon_cli.main([]) == 0 and given["keepers"] == (cards_keep.keep,)
