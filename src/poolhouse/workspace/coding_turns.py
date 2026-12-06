"""Person-started coding turns on maintained launchers, with native session resumes."""
from __future__ import annotations

import hashlib
import json
import multiprocessing
import queue
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from poolhouse import coding, coding_policy, errors, harnessing
from poolhouse.board import person
from poolhouse.fleet import conversation_graph as graph
from poolhouse.fleet.conversation_types import safe
from poolhouse.fleet.conversations import Conversations
from poolhouse.serve.process import kill_process_tree, started_at
from poolhouse.workspace import coding_events, localeffort

MAX_EVENT = 1048576


@dataclass
class Turn:
    conversation: str
    state: str = "starting"
    events: deque[dict] = field(default_factory=lambda: deque(maxlen=1024))
    sequence: int = 0
    process: Any = None
    cancelled: threading.Event = field(default_factory=threading.Event)
    changed: threading.Condition = field(default_factory=threading.Condition)
    session: str = ""
    text: str = ""
    streamed: bool = False
    error: str = ""
    output: Any = None
    cancellation: Any = None
    launch_authority: Any = None

    def emit(self, payload: dict) -> None:
        if self.output is not None:
            self.output.put(payload)
            return
        with self.changed:
            self.sequence += 1
            self.events.append({"sequence": self.sequence, **payload})
            self.changed.notify_all()

    def view(self) -> dict:
        return {"state": self.state, "session": self.session, "sequence": self.sequence, "error": self.error}

    def cancel(self) -> None:
        self.cancelled.set()
        process = self.process
        if process is None:
            return
        if isinstance(process, multiprocessing.process.BaseProcess):
            birth = started_at(process.pid)
            self.cancellation.set()
            process.join(timeout=3)
            if process.is_alive():
                deadline = time.monotonic() + 1
                kill_process_tree(process.pid, grace_s=1, reap_parent=False, expect_start=birth)
                process.join(timeout=max(0, deadline - time.monotonic()))
                if process.is_alive():
                    process.kill()
                    process.join(timeout=1)
        else:
            kill_process_tree(process.pid, grace_s=2)


def checked_project(resolve: Callable[[str, int], Path], ident: str, revision: int) -> tuple[Path, tuple[int, int]]:
    """Return the selected project path and its filesystem identity."""
    folder = resolve(ident, revision).resolve(strict=True)
    info = folder.stat()
    if not folder.is_dir():
        raise ValueError("Choose an existing project directory")
    return folder, (info.st_dev, info.st_ino)


def same_folder(project: str, identity: tuple[int, int]) -> None:
    """Refuse a project folder that is no longer the one chosen (replaced, moved or linked elsewhere)."""
    folder = Path(project)
    info = folder.stat()
    if folder.resolve(strict=True) != folder or (info.st_dev, info.st_ino) != identity:
        raise ValueError("The selected project changed. Choose it again.")


class Manager:
    def __init__(self, conversations) -> None:
        self.store = conversations
        self.turns: dict[str, Turn] = {}
        self.lock = threading.Lock()

    def start(self, cid: str, prompt: str, project: Callable[[str, int], Path], *, preview: bool = False) -> Turn:
        if not safe(cid) or not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 200000:
            raise ValueError("a turn needs an existing conversation and a nonempty message under 200000 characters")
        if type(preview) is not bool:
            raise ValueError("preview must be a boolean")
        conversation = self.store.get(cid)
        if conversation is None:
            raise ValueError("choose an existing conversation first")
        settings = conversation.settings
        if settings["harness"] not in coding.HARNESSES:
            raise ValueError("unsupported coding harness")
        coding_policy.Policy(settings["permissions"], settings["execution_mode"])
        try:
            found = harnessing.installed_binary(settings["harness"])
        except (ImportError, RuntimeError, OSError) as why:
            raise ValueError(f"the selected tool runtime could not be installed: {why}") from why
        if not found:
            raise ValueError(f"the selected tool runtime ({settings['harness']}) is not on this device, and Poolhouse cannot install it")
        folder, identity = checked_project(project, settings["project_id"], conversation.policy_revision)
        root = self.store.root.resolve()
        if folder == root or folder in root.parents or root in folder.parents:
            raise ValueError("the project and saved conversation directory must not overlap")
        with self.lock:
            previous = self.turns.get(cid)
            if previous and previous.state in ("starting", "running", "cancelling"):
                raise ValueError("this conversation already has a running turn")
            if sum(turn.state in ("starting", "running", "cancelling") for turn in self.turns.values()) >= 4:
                raise ValueError("four coding turns are already active")
            if len(self.turns) >= 128:
                for key, old in list(self.turns.items()):
                    if old.state not in ("starting", "running", "cancelling"):
                        del self.turns[key]
                        break
            turn = Turn(cid)
            context = multiprocessing.get_context("spawn")
            messages = context.Queue(maxsize=128)
            parent_authority, child_authority = context.Pipe()
            turn.cancellation = context.Event()

            def unchanged() -> bool:
                latest, latest_identity = checked_project(project, settings["project_id"], conversation.policy_revision)
                return latest == folder and latest_identity == identity

            if not unchanged():
                raise ValueError("The selected project changed. Choose it again.")
            parent = self._parent(str(folder))
            agent_prompt = prompt + ("\n\nPlace the browser-facing HTML, styles, scripts and assets in public/ for the live preview. Keep private files outside public/." if preview else "")
            process = context.Process(target=worker, args=(str(self.store.root), turn.conversation, conversation, agent_prompt,
                (messages, turn.cancellation, str(folder), identity, child_authority, parent)), daemon=True)
            turn.process = process
            self.turns[cid] = turn
            self.store.append(cid, "user", prompt)
            process.start()
            threading.Thread(target=self._collect, args=(turn, messages, parent_authority, unchanged), daemon=True).start()
        return turn

    def _collect(self, turn, messages, authority, unchanged) -> None:
        while True:
            try:
                payload = messages.get(timeout=.2)
            except queue.Empty:
                if turn.process.is_alive():
                    continue
                if turn.state not in ("completed", "cancelled", "failed"):
                    turn.state = "cancelled" if turn.cancelled.is_set() else "failed"
                    turn.error = "" if turn.cancelled.is_set() else "The coding worker ended before completing the turn"
                    turn.emit({"state": turn.state, "error": turn.error, "done": True})
                break
            if payload.get("authorize_launch") is True:
                allowed = False
                try:
                    allowed = unchanged() and turn.state != "cancelling" and not turn.cancelled.is_set()
                except (OSError, ValueError, RuntimeError, errors.Error):
                    pass
                finally:
                    authority.send(allowed)
                continue
            if "state" in payload:
                turn.state = payload["state"]
            if "session" in payload:
                turn.session = str(uuid.UUID(payload["session"]))
            if "error" in payload:
                turn.error = payload["error"]
            turn.emit(payload)
        turn.process.join(timeout=1)
        messages.close()
        authority.close()

    def status(self, cid: str) -> dict:
        turn = self.turns.get(cid)
        if turn:
            return turn.view()
        with graph.opened(self.store.root) as store:
            saved = store.get_doc(f"coding:{cid}", {})
        return {"state": "idle", "session": saved.get("session", ""), "sequence": 0, "previous_state": saved.get("state", "")}

    def cancel(self, cid: str) -> dict:
        turn = self.turns.get(cid)
        if turn and turn.state in ("starting", "running"):
            turn.state = "cancelling"
            turn.cancelled.set()
            if turn.cancellation is not None:
                turn.cancellation.set()
            threading.Thread(target=turn.cancel, daemon=True).start()
        return self.status(cid)

    def remove(self, cid: str) -> bool:
        """Stop an active turn before removing its conversation."""
        with self.lock:
            turn = self.turns.get(cid)
            if turn and turn.state in ("starting", "running", "cancelling"):
                turn.state = "cancelling"
                turn.cancel()
                if turn.process is not None and turn.process.is_alive():
                    raise RuntimeError("The coding worker is still running; the conversation was kept.")
            return self.store.remove(cid)

    def _run(self, turn: Turn, conversation, prompt: str, project: str, identity: tuple[int, int] | None = None) -> None:
        settings = conversation.settings
        fingerprint = hashlib.sha256(json.dumps({"model": conversation.model, **settings}, sort_keys=True).encode()).hexdigest()[:24]
        home = self.store.root / "harness" / conversation.id / fingerprint
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        with graph.opened(self.store.root) as store:
            previous = store.get_doc(f"coding:{conversation.id}", {})
        turn.session = (previous.get("session", "") if previous.get("fingerprint") == fingerprint else "")
        if settings["harness"] == "pi":
            turn.session = ""
        if not turn.session and conversation.messages:
            prompt = "Previous conversation:\n" + "\n\n".join(
                f"{message.role}: {message.content}" for message in conversation.messages) + "\n\nNew request:\n" + prompt
        try:
            if turn.cancelled.is_set():
                return
            turn.emit({"state": "starting"})
            harness = settings["harness"]
            if harness == "pi":
                args = ["--mode", "json", "--print", prompt]
            elif harness == "codex":
                args = ["exec", "--json", "--color", "never", "--skip-git-repo-check", "-"]
                if turn.session:
                    args = ["exec", "resume", "--json", "--skip-git-repo-check", turn.session, "-"]
            else:
                args = ["--print", "--verbose", "--output-format", "stream-json", "--include-partial-messages"]
                if turn.session:
                    args += ["--resume", turn.session]
            args = self._arguments(harness, args)
            # The signed-in owner's coding session uses the selected folder directly.
            launch_options = {"protected_paths": self._protected_paths(home), "sandbox": True} if self._sandboxed() else {}
            if harness != "pi" and (extras := self._extras(harness)):
                launch_options["extras"] = extras
            if harness == "pi":
                launch_options["max_turns"] = self._max_turns()
                launch_options["max_output_tokens"] = settings["max_output_tokens"]
                launch_options["effort"] = (localeffort.pick_for(prompt, settings["max_effort"])
                    if settings["effort"] == "auto" else localeffort.clamp(settings["effort"], settings["max_effort"]))
            result = coding.launch_coding_agent(conversation.model, coding_policy.Policy(settings["permissions"], settings["execution_mode"]),
                project, harness=harness, context=settings["context"], draft=settings.get("draft", "auto"), name=f"chat-{conversation.id}",
                parent=self._parent(project),
                harness_args=args, say=lambda text: turn.emit({"status": text}),
                **{f"run_{harness}": lambda confinement: self._process(turn, confinement, (home, harness, prompt, project, identity))},
                **launch_options)
            if result and not turn.cancelled.is_set():
                raise RuntimeError(turn.error or f"{harness} exited with status {result}")
        except (OSError, RuntimeError, ValueError, SystemExit) as error:
            if not turn.cancelled.is_set():
                turn.error = f"The coding launcher stopped with status {error.code}" if isinstance(error, SystemExit) else str(error)
                turn.emit({"error": turn.error})
        finally:
            if turn.text:
                self.store.append(conversation.id, "assistant", turn.text)
            turn.state = "cancelled" if turn.cancelled.is_set() else "failed" if turn.error else "completed"
            with graph.opened(self.store.root) as store, store.transaction():
                store.put_doc(f"coding:{conversation.id}", {**store.get_doc(f"coding:{conversation.id}", {}), "version": 1, "session": turn.session,
                    "fingerprint": fingerprint, "state": turn.state, "updated": time.time()})
            turn.emit({"state": turn.state, "done": True})

    def _protected_paths(self, _home: Path) -> tuple[str, ...]:
        return ()

    def _arguments(self, harness: str, args: list[str]) -> list[str]:
        """The arguments after ``--`` the harness is started with."""
        return args

    def _extras(self, harness: str) -> dict[str, str]:
        """The variables this caller sets for the harness (the closed environment names the rest of them)."""
        return {}

    def _parent(self, project):
        return person.session(project).name

    def _max_turns(self):
        return 60

    def _event(self, turn, row, harness) -> None:
        payload = coding_events.event(row, harness)
        if payload.get("blocked"):
            raise RuntimeError("Coding task blocked by approval policy: " + payload["blocked"])
        if payload.get("session"):
            turn.session = str(uuid.UUID(payload["session"]))
        if payload.get("error"):
            turn.error = str(payload["error"])
        if "delta" in payload:
            turn.streamed = True
            turn.text += payload["delta"]
        elif "text" in payload:
            text = payload.pop("text")
            if not turn.streamed:
                turn.text += ("\n\n" if turn.text else "") + text
                payload["delta"] = ("\n\n" if turn.text != text else "") + text
            turn.streamed = False
        if payload:
            turn.emit(payload)

    def _sandboxed(self) -> bool:
        """The signed-in owner's own coding turn works on the selected folder itself; a task worker, which nobody watches, stays confined (TaskManager)."""
        return False

    @staticmethod
    def _authorized(turn) -> bool:
        """Ask the parent to recheck the signed-in session, conversation policy and project just before the launch; False once the turn was cancelled."""
        turn.emit({"authorize_launch": True})
        while not turn.launch_authority.poll(.2):
            if turn.cancelled.is_set():
                return False
        if turn.launch_authority.recv() is not True:
            raise ValueError("The coding session or selected project changed. Choose it again.")
        return not turn.cancelled.is_set()

    def _process(self, turn, confinement, context) -> int:
        """Start the harness in ``confinement`` for one turn: the conversation's saved history is copied into the harness's config folder in the
        agent home before it starts, and what it wrote comes back after, so a native session resumes. The harness gets pipes, never a terminal."""
        home, harness, prompt, folder, identity = context
        config = confinement.config
        if config is not None and harness in ("codex", "claude"):
            for path in home.iterdir():
                destination = config / path.name
                if path.is_dir():
                    shutil.copytree(path, destination, dirs_exist_ok=True)
                elif not destination.exists():
                    shutil.copy2(path, destination)
        if config is not None and harness == "claude":
            self._relocate(config / "projects", confinement.cwd)
        if turn.cancelled.is_set():
            return 0
        if turn.launch_authority is not None and not self._authorized(turn):
            return 0
        if identity is not None:
            same_folder(folder, identity)
        with (home / "stderr.log").open("wb") as errors:
            process = confinement.popen(stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors)
            turn.process = process
            turn.state = "running"
            turn.emit({"state": turn.state})
            try:
                if harness == "pi":
                    process.stdin.close()
                else:
                    process.stdin.write(prompt.encode())
                    process.stdin.close()
                while line := process.stdout.readline(MAX_EVENT + 1):
                    if len(line) > MAX_EVENT:
                        raise RuntimeError("the harness emitted an oversized event")
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    self._event(turn, row, harness)
                return process.wait()
            finally:
                if process.poll() is None:
                    kill_process_tree(process.pid, grace_s=2)
                    process.wait()
                turn.process = None
                if config is not None and harness in ("codex", "claude"):
                    for path in config.iterdir():
                        if path.name in ("config.toml", "AGENTS.md", "auth.json"):
                            continue
                        destination = home / path.name
                        if path.is_dir():
                            shutil.copytree(path, destination, dirs_exist_ok=True)
                        else:
                            shutil.copy2(path, destination)

    @staticmethod
    def _relocate(projects: Path, folder: str) -> None:
        """A resumed Claude Code session is found by the working directory it ran in, and each launch works in a stage of its own: the saved
        transcripts of this conversation are put where the harness will look for them."""
        if not projects.is_dir():
            return
        here = projects / re.sub(r"[^A-Za-z0-9]", "-", folder)
        for earlier in [path for path in projects.iterdir() if path.is_dir() and path != here]:
            shutil.copytree(earlier, here, dirs_exist_ok=True)


def worker(root, cid, conversation, prompt, execution) -> None:
    output, cancellation, project, identity, authority, parent = execution
    turn = Turn(cid, output=output, launch_authority=authority)
    finished = threading.Event()
    def watch():
        while not finished.is_set():
            if cancellation.wait(.1):
                turn.cancel()
                return
    threading.Thread(target=watch, daemon=True).start()
    def stop(signum, frame):
        turn.cancelled.set()
        raise InterruptedError("The coding turn was cancelled")
    signal.signal(signal.SIGTERM, stop)
    try:
        same_folder(project, identity)
        manager = Manager(Conversations(root))
        manager._parent = lambda _project: parent
        manager._run(turn, conversation, prompt, project, identity)
    finally:
        finished.set()
        authority.close()
