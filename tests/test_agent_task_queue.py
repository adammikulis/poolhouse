"""One agent_tasks at a time on each slot of a model: real processes hold and wait for real tickets.

PLUMBING ONLY where an agent runs: no model is served, and the stand-in for OpenCode of `test_agent_task_run` is used.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time

import pytest
from agent_task_kit import agent_names, started
from test_agent_task_run import LEASED, delegating  # noqa: F401 - the fixture

from poolhouse import (
    agent_task_passes,
    agent_task_run,
    agent_task_store as store,
    agent_tasks,
    cards_run,
)

pytest_plugins = ["node_kit", "agent_task_kit"]
MODEL = "Qwen3.8-Flash-Next"
HOLD = """import sys, time
from poolhouse import agent_task_queue
with agent_task_queue.turn(sys.argv[1], sys.argv[2], float(sys.argv[3]), lambda at: print("queued", at, flush=True)):
    print("held", flush=True)
    time.sleep(600)
"""
EARLIER = """import sys, time
from poolhouse import home, lock
from poolhouse.files import write_json
folder = home.state("delegate-queue")   # where a runtime from before the rename keeps its tickets
folder.mkdir(parents=True, exist_ok=True, mode=0o700)
ticket = folder / "earlier.ticket"
write_json(ticket.with_suffix(".json"), {"model": sys.argv[1], "since": 0, "held": True})
with lock.only_one(ticket, wait=False):
    print("held", flush=True)
    time.sleep(600)
"""


@pytest.fixture
def asking(tmp_path, monkeypatch):
    """Start a process that asks for a slot as one agent_tasks, in the state of this test; every one is ended with it."""
    if not os.environ.get("POOLHOUSE_HOME"):
        monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "home"))
    made: list[subprocess.Popen] = []

    def ask(name: str, since: int, model: str = MODEL) -> subprocess.Popen:
        made.append(subprocess.Popen([sys.executable, "-c", HOLD, model, name, str(since)], stdout=subprocess.PIPE, text=True))
        return made[-1]

    yield ask
    for each in made:
        each.kill()
        each.wait(30)


def heard(process: subprocess.Popen) -> str:
    return process.stdout.readline().strip()


def test_they_work_one_at_a_time_in_order_and_a_dead_or_stopped_one_holds_nobody_up(asking):
    from poolhouse import agent_task_queue

    first = asking("first", 1)
    assert heard(first) == "held"
    second = asking("second", 2)
    assert heard(second) == "queued 1"
    third = asking("third", 3)
    assert heard(third) == "queued 2"
    fourth = asking("fourth", 4)
    assert heard(fourth) == "queued 3"
    third.terminate()   # a queued one is stopped: those behind move up, the holder keeps its slot
    third.wait(30)
    assert heard(fourth) == "queued 2"
    assert [each.name for each in agent_task_queue.line(MODEL)] == ["first", "second", "fourth"]
    first.kill()   # the holder dies with no word
    assert heard(second) == "held"
    assert heard(fourth) == "queued 1"
    second.kill()
    assert heard(fourth) == "held"


def test_a_ticket_an_earlier_runtime_holds_still_holds_the_slot_so_a_second_start_waits(asking):
    from poolhouse import agent_task_queue

    earlier = subprocess.Popen([sys.executable, "-c", EARLIER, MODEL], stdout=subprocess.PIPE, text=True)
    try:
        assert heard(earlier) == "held"
        assert "earlier is running" in agent_task_queue.taken(MODEL)
        told: list[int] = []
        entered = threading.Event()

        def start():
            with agent_task_queue.turn(MODEL, "later", 1, told.append):
                entered.set()

        starting = threading.Thread(target=start, daemon=True)
        starting.start()
        deadline = time.time() + 60
        while time.time() < deadline and not told:
            time.sleep(0.05)
        assert told == [1] and not entered.is_set(), "a start next to a held ticket of the earlier runtime must wait for it"
        earlier.kill()
        starting.join(60)
        assert entered.is_set()
    finally:
        earlier.kill()
        earlier.wait(30)


def test_more_slots_allow_that_many(asking, monkeypatch):
    from poolhouse import agent_task_queue

    monkeypatch.setattr(agent_task_queue, "recorded_servers", lambda: {1: {"model": MODEL, "parallel": 2}})
    monkeypatch.setattr(agent_task_queue.admission, "live", lambda _entry: True)
    with agent_task_queue.turn(MODEL, "one", 1, pytest.fail):
        assert agent_task_queue.taken(MODEL) == ""
        with agent_task_queue.turn(MODEL, "two", 2, pytest.fail):
            assert "one is running" in agent_task_queue.taken(MODEL)
    assert agent_task_queue.line(MODEL) == []


def test_the_card_runner_reads_the_same_queue_and_gives_its_slot_to_one_that_waits(asking):
    host = cards_run.Host(start=lambda _words: 0, measuring=lambda: None, model=MODEL)
    assert heard(asking("card", 1)) == "held"
    assert "card is running" in cards_run._not_free(host)[0]
    assert heard(asking("lead", 2)) == "queued 1"
    assert cards_run._intruder(host, "card") == "lead waits for the model's slot"


@pytest.mark.skipif(sys.platform == "win32", reason="an agent's bounded shell is a POSIX one")
@pytest.mark.parametrize("end", ["the one ahead dies", "it is stopped"])
def test_a_delegate_behind_another_is_queued_until_that_one_ends_or_it_is_stopped(delegating, asking, monkeypatch, capsys, end):  # noqa: F811
    node, lead, project, _outside = delegating
    assert started("--task", "mode:retries", "--project", str(project), "--edit") == 0
    [name] = agent_names(node, lead)
    ahead = asking("ahead", 0, store.load(name).model)
    assert heard(ahead) == "held"
    monkeypatch.setattr(agent_tasks.jobs, "alive", lambda _kind, home: os.getpid())
    monkeypatch.setattr(agent_tasks.jobs, "stop", lambda _kind, home, say: os.kill(os.getpid(), signal.SIGTERM) or True)
    seen: list[object] = []

    def act_when_queued():
        deadline = time.time() + 60
        while time.time() < deadline and store.status(name).get("state") != "queued":
            time.sleep(0.05)
        agent_tasks.main(["status", name])
        seen.extend([store.status(name).get("detail"), len(LEASED)])
        if end == "it is stopped":
            agent_tasks.main(["stop", name])
        else:
            ahead.kill()

    acting = threading.Thread(target=act_when_queued, daemon=True)
    acting.start()
    agent_task_run.run(name)
    acting.join(30)
    assert seen == ["position 1 in the queue for the model's slot", 0]
    assert " queued " in capsys.readouterr().out
    if end == "it is stopped":
        assert (store.result(name)["state"], len(LEASED), ahead.poll()) == ("stopped", 0, None)
    else:
        assert len(LEASED) == 1 and store.result(name)["state"] != "stopped"


@pytest.mark.parametrize("edit", [True, False])
def test_every_local_agents_prompt_says_delivery_ends_with_the_merged_change_installed(edit):
    said = agent_task_passes.brief_of(store.AgentTask("one", "lead", "board", "task", ".", MODEL, edit=edit))
    for needed in ("merged into development and installed", "`git pull --ff-only` in the primary checkout", "`poolhouse runtime ensure`",
                   "poolhouse-traind", "Never install an unreviewed branch", "next step"):
        assert needed in said
