"""What keeps the card runner going with no session open: the device's host starts a runner that is wanted and not running, the runner tells
each live lead once what waits for one, and remembers the shape of the card model's server to ask the broker for. The board here is the
`Board` below, a record of who is live and what was posted; no node, model or broker is reached."""

from __future__ import annotations

import os
import time
import types
from pathlib import Path

from cards_kit import card, committed, git, project
from test_cards_run import release

from poolhouse import cards_keep, cards_ledger, files, hub, jobs
from poolhouse.cli import daemon as daemon_cli
from poolhouse.serve import holding
from poolhouse.serve.matching import model_matches
from poolhouse.serve.process import started_at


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
    assert teller.tell({"one": "review branch agent/run-1"}) == ["lead-one"]
    assert teller.tell({"one": "review branch agent/run-1"}) == [], "told once"
    board.live.append(board.agent("lead-two"))
    assert teller.tell({"one": "review branch agent/run-1"}) == ["lead-two"]
    assert [to for to, _body in board.posts] == ["lead-one", "lead-two"], "never the runner's own session or a subagent"
    assert board.posts[0][1].startswith("[from the card runner]")


def test_a_low_queue_is_news_until_more_cards_come():
    listing = {"cards": [{"id": "junk-card", "state": "ready"}], "held": ""}
    assert any("queue is low" in line for line in cards_keep.notices(listing, []).values())
    many = {"cards": [{"id": f"card-{n}", "state": "ready"} for n in range(5)], "held": ""}
    assert list(cards_keep.notices(many, ["a need"]).values()) == ["a need"]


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


def test_the_runners_hold_is_found_by_its_own_id_with_its_holders_pid_and_given_back_by_that_id(monkeypatch):
    """The record `holding.up` keeps, as it keeps it; the hold's id is no broker lease."""
    pid = os.getpid()
    made = holding.Hold(id=os.urandom(4).hex(), shape="shape", model="Qwen4-35B-A3B-UD-Q6_K_XL.gguf", context=262_144, parallel=1, status="queued", pid=pid,
                        started=started_at(pid) or 0.0, since=time.time())
    holding._write(made)
    files.write_json(cards_ledger.folder() / cards_keep.SERVED, {"hold": made.id})
    found = cards_keep.own_hold()
    assert found is not None and (found.id, found.pid, found.lease) == (made.id, pid, "")
    downed: list[str] = []
    monkeypatch.setattr(cards_keep.public, "down", lambda target: downed.append(target) or [target])
    assert cards_keep.unserve() == f"gave back its hold {made.id}" and downed == [made.id] and cards_keep.unserve() == ""
    files.write_json(cards_ledger.folder() / cards_keep.SERVED, {"hold": "0badc0de"})
    assert cards_keep.own_hold() is None and cards_keep.unserve() == "", "a hold whose holder is gone is forgotten"


def test_the_runners_server_is_given_back_by_its_holder_once_unused(monkeypatch):
    seen: list = []
    monkeypatch.setattr(cards_keep.public, "held", lambda model, size, terms, **_more: seen.append(terms) or types.SimpleNamespace(
        lease="1a2b3c4d", model=model, state="queued"))
    monkeypatch.setattr(hub, "located", lambda _name: "/models/Qwen4-35B-A3B-UD-Q6_K_XL.gguf")
    cards_keep.serve()
    [terms] = seen
    assert terms.idle_s == cards_keep.HOLD_IDLE_S > 0 and not terms.wait, "a runner that ends or is held leaves nothing up for long"


def test_the_device_daemon_command_hands_the_card_keeper_to_the_host(monkeypatch):
    given: dict = {}
    monkeypatch.setattr(daemon_cli.runtime, "forward", lambda *_a: False)
    monkeypatch.setattr(daemon_cli.daemon, "run", lambda argv, **more: given.update(more) or 0)
    assert daemon_cli.main([]) == 0 and given["handed"].keepers == (cards_keep.keep,)


def asked_of_the_broker(monkeypatch, *, installed: bool = True) -> list:
    """Plumbing only: the broker is replaced by a recorder, so no model is loaded; ``installed`` says whether the hub finds the card model."""
    seen: list = []
    monkeypatch.setattr(hub, "located", lambda _name: "/models/Qwen4-35B-A3B-UD-Q6_K_XL.gguf" if installed else None)
    monkeypatch.setattr(cards_keep.public, "held", lambda model, size, terms, **more: seen.append((model, size, more)) or types.SimpleNamespace(
        lease="1a2b3c4d", model=model, state="queued"))
    return seen


def test_every_ask_for_the_card_model_is_the_owners_quant_window_and_depth(monkeypatch):
    """The owner chose the quant, the window and the depth: a server of the model seen up in another quant or window (a shape an earlier runner
    kept) changes none of them, on the first ask or any later one."""
    files.write_json(cards_ledger.folder() / cards_keep.SERVED,
                     {"shape": {"model": "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf", "context": 262_144, "parallel": 1}})
    seen = asked_of_the_broker(monkeypatch)
    cards_keep.serve()
    cards_keep.serve()
    assert seen == [("Qwen4-35B-A3B-UD-Q6_K_XL", (1_048_576, 1), {"ahead": 2})] * 2


def test_the_runner_with_the_card_model_not_installed_says_so_and_asks_for_nothing(monkeypatch):
    seen = asked_of_the_broker(monkeypatch, installed=False)
    said = cards_keep.serve()
    assert seen == [] and "not installed" in said and "Qwen4-35B-A3B-UD-Q6_K_XL" in said and "\n" not in said


def test_every_quant_of_the_card_model_is_the_card_model():
    assert model_matches("Qwen4-35B-A3B-UD-Q6_K_XL-00001-of-00002.gguf", cards_keep.CARD_MODEL)
    assert not model_matches("Qwen3.8-Flash-Next-UD-IQ2_XS-00001-of-00003.gguf", cards_keep.CARD_MODEL)
