"""The computer of the phone check's ``join`` step: a real Poolhouse node in temporary state of its own (its own keystore file, never
the account's home, pool or daemon), which founds a pool and shows the join code its Pool screen shows.

The node is started as the tests start a computer's (``tests/computers_kit.py``), on this computer's loopback on a port of its own; it
sends no beacon. An emulator reaches it at 10.0.2.2, an address on its own network, as a phone on the computer's Wi-Fi reaches the
computer: Android asks the same permission for it. The picture for the emulator's camera is drawn in
headless Chromium by the web app's own components (``qr-code.html``, ``pool-actions.html``).

For the ``devices`` step the computer also serves its daemon to the pool, shares one project with the phone and has one agent run on it.
For ``approvals`` one agent's session asks to link two projects, which the phone has chosen to approve.
PLUMBING ONLY: the run's process is a sleeping interpreter and its words say they are a canned response; no model and no harness run.
"""

from __future__ import annotations

import contextlib
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMPONENTS = ROOT / "src" / "poolhouse" / "fleet" / "web" / "components"
EMULATOR_SEES = "10.0.2.2"
"""This computer as an emulator's own network has it."""
NAME = "check"
"""The pool's name."""
CODE_S = 600
CANNED = "[CANNED RESPONSE, NOT A MODEL]"
"""What every word standing in for a model's says."""
"""Seconds a join code stays open."""
#: The camera picture: an emulator's upright phone sees only its left 720 columns, so the code sits left of the middle.
PICTURE = (1280, 960)
SIDE, CENTRE = 460, 500


def draw(address: str, code: str, picture: Path) -> None:
    """``picture``: the QR code the computer's Pool screen draws for ``address`` and ``code``, as a camera is shown it."""
    from playwright.sync_api import sync_playwright

    parts = "".join((COMPONENTS / name).read_text(encoding="utf-8") for name in ("qr-code.html", "pool-actions.html"))
    with sync_playwright() as playwright, contextlib.closing(playwright.chromium.launch()) as browser:
        page = browser.new_page(viewport={"width": PICTURE[0], "height": PICTURE[1]})
        page.set_content("<body style='margin:0;background:#fff'><script>window.fleetModel={el(){}}</script>" + parts)
        page.evaluate("""([address, code, side, centre, height]) => {
            const M = window.fleetModel, drawn = M.qrCode(M.joinLink(address, {code}), "Join code");
            drawn.style.cssText = `position:absolute;width:${side}px;height:${side}px;left:${centre - side / 2}px;top:${(height - side) / 2}px`;
            document.body.append(drawn);
        }""", [address, code, SIDE, CENTRE, PICTURE[1]])
        page.screenshot(path=str(picture))


class PoolComputer:
    def __init__(self, computer: object, picture: Path):
        self.computer, self.picture = computer, picture
        self.ends: list = []
        self.run_name = ""

    def invite(self) -> str:
        """Opens a join window, draws its code for the camera and returns the address the code carries."""
        import poolhouse as ph

        made = ph.pool.add_device(CODE_S, "owner")
        address = f"{EMULATOR_SEES}:{self.computer.port}"
        draw(address, str(made["code"]), self.picture)
        return address

    def members(self) -> list[dict]:
        """The other devices the computer's node lists as members, each with how the computer reaches it."""
        return [m for m in self.computer.status()["members"] if m["status"] == "active" and not m["self"]]

    def own_name(self) -> str:
        return next(m["name"] for m in self.computer.status()["members"] if m["self"])

    def serve(self) -> None:
        """The computer's daemon, answering the pool where the emulator reaches it."""
        from remote_client_support import RemoteClientServer

        from poolhouse.board.service_binding import Keeper
        from poolhouse.fleet import service_pool, tls
        from poolhouse.fleet.api import Daemon, make_handler
        from poolhouse.fleet.jobs import JobRunner

        files = self.computer.root / "served"
        files.mkdir(exist_ok=True)
        identity = tls.identity(self.computer.root / "service", NAME)
        pool = service_pool.Pool(self.computer.state)
        runner = JobRunner(self.computer.root / "served-jobs", files)
        daemon = Daemon(runner, files, "owner-token-of-the-check", name=NAME, members=pool, report=lambda: {},
                        service_identity=lambda: identity)
        server = RemoteClientServer(make_handler(daemon), tls=tls.member_context(identity, pool))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        keeper = Keeper(self.computer.state, lambda: identity, lambda: f"https://{EMULATOR_SEES}:{server.server_port}")
        self.ends += [runner.shutdown, server.server_close, server.shutdown, keeper.close]
        if not keeper.check():
            raise RuntimeError("the computer's node would not vouch for its daemon")
        keeper.start()

    def share_a_run(self) -> str:
        """A project of this computer given to the phone, with one plumbing run going on it; the run's name."""
        from poolhouse import agent_devices, agent_job_record, jobs
        from poolhouse.board import person, place, session as sessions

        tree = self.computer.root / "plumbing"
        tree.mkdir()
        subprocess.run(["git", "init", "-q", str(tree)], check=True)
        client = agent_devices.client_of(self.computer.state)
        board = place.take(client, tree, tree.resolve())
        for member in self.members():
            person.on(client, board).call("board_share", device=member["fingerprint"], board=board, shared=True)
        name = sessions.register(client, board, sessions.Native("", "claude-code", "plumbing-run")).name
        runner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3600)"], start_new_session=True)
        threading.Thread(target=runner.wait, daemon=True).start()
        self.ends.append(runner.kill)
        agent_job_record.save(agent_job_record.AgentJob(name, "lead-1", board, f"PLUMBING ONLY task {CANNED}", str(tree),
                                                        "Plumbing-Q4.gguf"))
        jobs.begin(jobs.save(jobs.Job(kind=agent_job_record.KIND, argv=("stand-in",), id=name)), pid=runner.pid)
        agent_job_record.set_phase(name, "working", "alias")
        agent_job_record.append(name, "text", text=f"{CANNED} plumbing event")
        self.run_name = name
        return name

    def steers(self) -> list[dict]:
        """The messages the run's record holds."""
        from poolhouse import agent_job_record

        return [event for event in agent_job_record.every(self.run_name) if event["kind"] == "steer"]

    def running(self) -> bool:
        from poolhouse import agent_job_record

        return bool(agent_job_record.view(self.run_name)["live"])

    def agent(self) -> None:
        """PLUMBING ONLY: a session of an agent on one project of this computer and a second project it would link to; no model runs."""
        from poolhouse import agent_devices
        from poolhouse.board import person, place, session as sessions

        client = agent_devices.client_of(self.computer.state)
        for member in self.members():   # "This is my device", as the person presses it on the computer's Pool page
            person.on(client, place.DEVICE).call("device_trust", device=member["fingerprint"], trusted=True)
        made = []
        for project in ("ledger", "lab"):
            tree = self.computer.root / project
            tree.mkdir()
            subprocess.run(["git", "init", "-q", str(tree)], check=True)
            made.append(place.take(client, tree, tree.resolve()))
        self.lab, self.of = made[1], f"{made[0]}>{made[1]}"
        held = sessions.register(client, made[0], sessions.Native("", "claude-code", "plumbing-approvals"))
        self.asker = sessions.Session(client, made[0], held.token, held.name)

    def link(self) -> str:
        """What the agent is told when it links its project to the other one; empty when it was done."""
        from poolhouse.board.client import NodeError

        try:
            self.asker.call("link", to=self.lab, channels=[], mode="rw")
        except NodeError as why:
            return str(why)
        return ""

    def ask(self):
        """The agent's request to link, as `approval request` makes it."""
        from poolhouse.board import autoapprove
        from poolhouse.board.approval import Ask

        return autoapprove.request(self.asker, [Ask("link_write", self.of)])

    def request(self, ident: str) -> str:
        return str(self.asker.call("approval_status", id=ident)["state"])

    def waits(self) -> list[str]:
        return list(self.asker.call("approval_waits")["actions"])

    def close(self) -> None:
        for end in reversed(self.ends):
            end()


@contextlib.contextmanager
def pooled(out: Path) -> Iterator[PoolComputer]:
    """A computer that has founded a pool, while the block runs; its node is stopped and its state removed afterwards."""
    sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "scripts"), str(ROOT / "src")]
    import computers_kit
    import pytest
    import testnode

    import poolhouse as ph

    binary = testnode.ensure(ROOT)
    out.mkdir(parents=True, exist_ok=True)
    patch = pytest.MonkeyPatch()
    try:
        with computers_kit.computers(Path(binary), patch, "127.0.0.1") as (computer,):
            computer.use()
            ph.pool.found(NAME)
            made = PoolComputer(computer, out / "pool-code.png")  # the sample computer writes join-code.png
            made.invite()  # the camera is given the picture's path when the emulator starts, so there is one before it does
            try:
                yield made
            finally:
                made.close()
    finally:
        patch.undo()
