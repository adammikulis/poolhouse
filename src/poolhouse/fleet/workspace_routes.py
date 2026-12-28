"""Dataset browsing and monitored workspace jobs."""

from __future__ import annotations

import importlib.metadata
import json
import shlex
from pathlib import Path

from poolhouse.command import PREFIX, TOOLS
from poolhouse.contracts import recipes
from poolhouse.files import write_json
from poolhouse.studio.dataset_assets import reserved

from .dataset_routes import route as dataset_route
from .files import safe_relpath
from .jobs import DaemonError
from .request_fields import field, object_body

PURPOSES = {
    "graph": "Serve the graph exploration workspace.", "store": "Inspect and manage graph stores.",
    "world": "Build and inspect world models.",
    "speech": "Transcribe audio and synthesize speech.", "security": "Inspect security configuration and network policy.",
    "audit": "Audit redaction and data handling.", "credentials": "Manage credentials for model providers.",
    "doctor": "Check installation, dependencies and machine readiness.", "setup": "Configure the local installation.",
    "workspace": "Coordinate working directories and project tasks.", "jobs": "Inspect and manage queued work.",
    "suite": "Run training and evaluation suites.", "agent": "Run model-driven agent jobs.",
    "claude": "Run the coding-agent bridge.",
    "mcp": "Expose tools through the Model Context Protocol.", "serve": "Serve models and manage inference.",
    "draft": "Manage speculative decoding draft heads.", "chat": "Converse with an agent, plan tasks and approve model-driven operations.",
    "memory": "Inspect, add, confirm, link, forget and export agent memory facts.",
    "surface": "Inspect retrieval and extraction surfaces.", "walk": "Traverse and inspect graph data.",
    "decide": "Ask closed questions, calibrate and evaluate decision models.",
    "pool": "Found or join a pool, inspect members and manage membership.",
    "reputation": "Inspect how every source has behaved.", "log": "Read the activity log.",
    "bench": "Measure model accuracy, throughput and resource use.", "models": "Discover, download and inspect models.",
    "gym": "Run, train and evaluate simulator policies.", "train-run": "Train a supervised recipe.",
    "train-tools": "Prepare and train tool-calling models.", "train-decider": "Fine-tune decision models.",
    "traind": "Start the local daemon and job queue.", "help": "Explore installed poolhouse commands.",
}


def commands() -> list[dict[str, str]]:
    """The commands a job may run: the routed tools and the installed ``poolhouse-<word>`` scripts, each by its word."""
    entries = {point.name.removeprefix(PREFIX): point.value for point in importlib.metadata.entry_points(group="console_scripts")
               if point.name.startswith(PREFIX)}
    return [{"name": word, "entry": entry,
             "description": PURPOSES.get(word, "Inspect options and run this specialist workflow.")}
            for word, entry in sorted({**entries, **TOOLS}.items())]


class WorkspaceRoutes:
    """Authenticated data and job operations."""

    def route(self) -> bool:
        if not self.path.startswith("/ui/workspace/"):
            return super().route()
        try:
            return self._workspace()
        except (DaemonError, ValueError, OSError) as exc:
            self.send(400, {"error": str(exc)})
            return True

    def _workspace(self) -> bool:
        if dataset_route(self):
            return True
        runner = self.ui.runner
        if self.path == "/ui/workspace/recipes" and self.method == "GET":
            self.send(200, {"recipes": recipes()})
            return True
        if self.path == "/ui/workspace/commands" and self.method == "GET":
            self.send(200, {"commands": commands()})
            return True
        if runner is None:
            self.send(501, {"error": "Start poolhouse-traind to use datasets and monitored jobs."})
            return True
        root = runner.files_root
        if self.path == "/ui/workspace/files" and self.method == "GET":
            return self._files(root)
        if self.path == "/ui/workspace/file" and self.method == "GET":
            path = self._dataset_path(root, self.asked("path"))
            with path.open("rb") as source:
                raw = source.read(1_000_001)
            self.send(200, {"path": path.relative_to(root).as_posix(), "text": raw[:1_000_000].decode("utf-8", "replace"),
                            "truncated": len(raw) > 1_000_000})
            return True
        if self.path == "/ui/workspace/file" and self.method == "POST":
            req = object_body(self)
            path = self._dataset_path(root, field(req, "path", str, ""))
            content = field(req, "text", str, "")
            if len(content.encode()) > 10_000_000:
                raise ValueError("Dataset upload limit is 10 MB; put larger files in the folder directly.")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8", newline="") as target:
                target.write(content)
            self.send(201, {"path": path.relative_to(root).as_posix()})
            return True
        if self.path == "/ui/workspace/jobs" and self.method == "GET":
            self.send(200, {"jobs": runner.snapshot(), "capacity": runner.status()})
            return True
        if self.path == "/ui/workspace/jobs" and self.method == "POST":
            return self._submit(root)
        prefix = "/ui/workspace/jobs/"
        if self.path.startswith(prefix):
            parts = self.path[len(prefix):].split("/")
            job = runner.jobs.get(parts[0])
            if job is None:
                self.send(404, {"error": "No such job."})
                return True
            if self.method == "POST" and parts[1:] == ["stop"]:
                self.send(200, runner.stop(job.id).public())
                return True
            if self.method == "GET":
                return self._job_detail(runner, job)
        self.send(405, {"error": "Unsupported workspace route or method."})
        return True

    @staticmethod
    def _dataset_path(root, relative):
        path = safe_relpath(root, relative)
        if reserved(relative) or reserved(path.relative_to(root.resolve())):
            raise ValueError('Choose an imported dataset through its current dataset resource.')
        return path

    def _files(self, root: Path) -> bool:
        rel = self.asked("path")
        path = self._dataset_path(root, rel) if rel else root.resolve()
        rows = []
        if path.exists():
            for child in sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name)):
                resolved = child.resolve()
                if (not resolved.is_relative_to(root.resolve()) or reserved(child.relative_to(root))
                        or reserved(resolved.relative_to(root.resolve()))):
                    continue
                rows.append({"name": child.name, "path": child.relative_to(root).as_posix(),
                             "directory": child.is_dir(), "bytes": child.stat().st_size})
        self.send(200, {"path": path.relative_to(root).as_posix() if rel else "",
                        "root": str(root), "files": rows})
        return True

    def job_commands(self) -> tuple[str, ...]:
        """Commands a job may name that are not console scripts."""
        return ()

    def job_launch(self, command: str, args: list[str], root: Path) -> tuple[list[str], dict[str, str] | None]:
        """The argv and environment a submitted command runs with."""
        return ["poolhouse", command, *args], None

    def _submit(self, root: Path) -> bool:
        req = object_body(self)
        command = field(req, "command", str, "")
        if command not in {entry["name"] for entry in commands()} | set(self.job_commands()):
            raise ValueError("Choose an installed poolhouse command.")
        args = req.get("args", [])
        if not isinstance(args, list) or any(not isinstance(a, str) for a in args):
            raise ValueError("Arguments must be a list of strings.")
        if "--detach" in args:
            raise ValueError("Workspace jobs are monitored directly; remove --detach.")
        argv, environment = self.job_launch(command, args, root)
        metadata = field(req, "metadata", dict, {})
        name = field(req, "name", str, command)
        if field(req, "preview", bool, False):
            self.send(200, {"argv": argv, "command": shlex.join(argv)})
            return True
        root.mkdir(parents=True, exist_ok=True)
        job = self.ui.runner.submit(name, argv, str(root), env=environment)
        if isinstance(metadata, dict):
            write_json(self.ui.runner.job_dir(job.id) / "workspace.json", {**metadata, "version": 1})
        self.send(202, job.public())
        return True

    def _job_detail(self, runner, job) -> bool:
        log = runner.log_path(job.id)
        text = ""
        if log.exists():
            with log.open("rb") as source:
                source.seek(max(0, log.stat().st_size - 100_000))
                text = source.read().decode("utf-8", "replace").replace("\r\n", "\n")
        metrics = runner.job_dir(job.id) / "metrics.jsonl"
        rows = []
        if metrics.exists():
            with metrics.open() as source:
                for line in source:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        continue
            rows = rows[-200:]
        metadata = runner.job_dir(job.id) / "workspace.json"
        self.send(200, {"job": job.public(), "log": text,
                        "metrics": rows, "metadata": json.loads(metadata.read_text()) if metadata.exists() else {}})
        return True
