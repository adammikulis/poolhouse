"""Two real daemons on loopback whose bench is a small script rather than a model, and the runs they keep.

Only three things are stood in for: the memory a member may use, the commit it runs, and the launch of `python -m poolhouse.bench --detach`.
Every name is invented.
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from poolhouse.fleet.api import Daemon, make_handler
from poolhouse.fleet.daemon import load_or_create_token
from poolhouse.fleet.jobs import JobRunner
from poolhouse.fleet.measuring import BenchHost, BenchRequest
from poolhouse.fleet.remote import Member
from poolhouse.http import Server
from poolhouse.platform import process_group_kwargs
from tests.command_support import any_command

G = 2**30
COMMIT = "ab12cd3"


# -- a bench that is a script --------------------------------------------------------
def scripted_launch(*, seconds: float = 1.5, says: str = "kept as bench:tried:20260902T101010",
                    fails: bool = False):
    """A `BenchHost.launch`: starts a child in its own session that writes ``says`` to a
    log under ``home/logs`` after ``seconds`` -- or ``error: ...`` and exit 1 -- and
    returns (pid, log) as `detach_bench` does. The child is reaped by a thread so its pid
    goes when it exits, the way a detached bench's does once launchd has it."""
    calls: list[list[str]] = []

    def launch(line, home: Path, python: Path):
        calls.append(list(line))
        launch.pythons.append(python)
        logs = home / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        log = logs / f"sweep-{len(calls)}-{int(time.time() * 1000)}.log"
        line_said = "error: boom, nothing kept" if fails else says
        code = (f"import time; time.sleep({seconds}); print({line_said!r}, flush=True); "
                f"raise SystemExit({1 if fails else 0})")
        with log.open("ab") as out:
            out.write(f"argv: {' '.join(line)}\n".encode())
            proc = subprocess.Popen([sys.executable, "-c", code], stdout=out,
                                    stderr=subprocess.STDOUT, **process_group_kwargs())
        threading.Thread(target=proc.wait, daemon=True).start()
        return proc.pid, log

    launch.calls = calls
    launch.pythons = []
    return launch


@dataclass
class Box:
    """One fake daemon: its client, its host, and where it keeps things."""

    name: str
    member: Member
    host: BenchHost
    runner: JobRunner
    home: Path
    httpd: Server

    @property
    def store(self) -> Path:
        return self.home / "runs.ladybug"


def a_box(tmp_path: Path, name: str, *, room: int, launch=None, busy: bool = False) -> Box:
    root = tmp_path / name
    files = root / "files"
    files.mkdir(parents=True)
    home = root / "bench"
    token = load_or_create_token(root)
    runner = JobRunner(root, files)
    host = BenchHost(runner, home=home, room=lambda: room,
                     launch=launch or scripted_launch(), name=name)
    host.commit, host.poll_s, host.machine = COMMIT, 0.1, f"id-{name}"

    def report():
        return {"cpus": 8, **host.report()}

    httpd = Server(("127.0.0.1", 0),
                                make_handler(Daemon(runner, files, token, name, report, bench=host,
                                         command=any_command)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    member = Member(f"http://127.0.0.1:{httpd.server_address[1]}", token)
    box = Box(name=name, member=member, host=host, runner=runner, home=home, httpd=httpd)
    if busy:
        box.member.submit([sys.executable, "-c", "import time; time.sleep(30)"], name="training")
        deadline = time.time() + 5
        while time.time() < deadline and not runner.status()["busy"]:
            time.sleep(0.05)
    return box


def a_job(*models: str, needs: dict | None = None, commit: str = COMMIT, label: str = "sweep"):
    line = ["sweep", "--short"]
    for m in models:
        line += ["--serve", m]
    return BenchRequest(argv=tuple(line), models=models, commit=commit, kept_label=label,
               needs=needs or dict.fromkeys(models, 4 * G))


def kept_run(store: Path, label: str, at: str, *, invented: bool = True, hits: int = 2) -> str:
    """A run in ``store`` as `save` would keep it: rows over the invented community."""
    from poolhouse.bench import invented_digest
    from poolhouse.graph.store import GraphStore

    rows = [{"label": label, "question": f"q{n}?", "expected": ["person:iris"],
             "shown": ["person:iris"] if n < hits else [], "seconds": 3.0, "calls": 2,
             "prompt_tokens": 900, "cached_tokens": 300, "processed_tokens": 600,
             "completion_tokens": 80, "answer_chars": 120, "error": "", "steps": ""}
            for n in range(4)]
    server = {"model": "invented-4B.gguf", "context": 32768, "slots": 1, "binary": "/b/llama",
              "graph": invented_digest() if invented else "someone-elses-graph"}
    key = f"bench:{label}:{at.replace('-', '').replace(':', '')}"
    with GraphStore(store) as held:
        held.put_doc(key, {"at": at, "label": label, "server": server, "rows": rows})
    return key


def later(seconds: float) -> str:
    return time.strftime("%FT%T", time.localtime(time.time() + seconds))


def discovery_stub(monkeypatch, clients):
    """`poolhouse.fleet.roster.members` and `poolhouse.fleet.roster.client_for` answering with
    ``clients`` (``{name: Member}``), so `ops._discovered` runs for real over them."""
    from poolhouse.fleet import roster

    monkeypatch.setattr(roster, "members", lambda **kw: [{"name": n} for n in clients])
    monkeypatch.setattr(roster, "client_for", lambda row, **kw: clients[row["name"]])
