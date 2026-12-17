"""Durable workflows, execution snapshots and submission identities."""

from __future__ import annotations

import copy
import hashlib
import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from poolhouse.graph import GraphStore

from .run_records import RunRecords


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


class Conflict(ValueError):
    def __init__(self, message: str, copy: dict | None = None) -> None:
        super().__init__(message)
        self.copy = copy


class StudioStore:
    """Persist Studio records in the graph under one transaction lock, except a run: that is a job of kind `studio` in a store of its
    own beside the graph (``<name>-runs``, `RunRecords`), and every call that names the kind ``run`` reaches it."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.graph = GraphStore(path)
        self.runs = RunRecords(path.with_name(path.stem + "-runs"))
        self.lock = threading.RLock()

    def close(self) -> None:
        with self.lock:
            self.graph.close()

    def records(self, kind: str, scope: str) -> list[dict]:
        with self.lock:
            if kind == "run":
                return [row for ident in self.runs.ids() if self.runs.scope(ident) == scope and (row := self.runs.get(ident))]
            rows = self.graph.query("MATCH (n:Node) WHERE n.kind=$kind RETURN n.id AS id",
                                    {"kind": "studio." + kind})
            values = [self.graph.get_doc(row["id"]) for row in rows]
            return [copy.deepcopy(row) for row in values if row and row.get("scope") == scope]

    def get(self, kind: str, ident: str, scope: str) -> dict:
        with self.lock:
            row = self.runs.get(ident) if kind == "run" else self.graph.get_doc(f"studio.{kind}:{ident}")
            if not row or row.get("scope") != scope:
                raise KeyError("No such Studio " + kind + ".")
            return copy.deepcopy(row)

    def find(self, kind: str, ident: str) -> dict | None:
        """The row of ``kind`` named ``ident`` whatever its scope, or None: for the service's own code, which holds no principal
        (`get` answers a principal's scope only)."""
        with self.lock:
            row = self.runs.get(ident) if kind == "run" else self.graph.get_doc(f"studio.{kind}:{ident}")
            return copy.deepcopy(row) if row else None

    def put(self, kind: str, row: dict) -> dict:
        with self.lock:
            if kind == "run":
                return self.runs.save(row)
            with self.graph.transaction():
                key = f"studio.{kind}:{row['id']}"
                self.graph.upsert_node({"id": key, "kind": "studio." + kind,
                                        "label": row.get("title", row["id"])})
                self.graph.put_doc(key, row)
                return copy.deepcopy(row)

    @staticmethod
    def run_id(principal: dict, key: str) -> str:
        """The run a submission makes: named by who submitted it and under what key, so that the same submission is the same run."""
        return digest({"principal": principal, "key": key})[:32]

    def discard_run(self, ident: str) -> None:
        """Remove the run ``ident`` and nothing else: a submission that failed after it was made takes it back."""
        with self.lock:
            self.runs.remove(ident)

    def tracked_runs(self) -> list[dict]:
        """Read unresolved run pointers, independent of completed history size."""
        with self.lock:
            return self.runs.tracked()

    def child_run(self, job: str) -> tuple[dict, dict] | None:
        """The active run and the node of it that owns the child ``job``, found among the runs that are not over and nowhere else."""
        with self.lock:
            for run in self.runs.tracked():
                if run["state"] not in {"queued", "running"}:
                    continue
                for node in run["graph"]["nodes"]:
                    if run["nodes"].get(node["id"], {}).get("job_id") == job:
                        return run, node
            return None

    def save_workflow(self, scope: str, title: str, graph: dict, *,
                      ident: str | None = None, revision: int | None = None) -> dict:
        with self.lock, self.graph.transaction():
            current = self.get("workflow", ident, scope) if ident else None
            conflict = current is not None and revision != current["revision"]
            row = {"id": uuid.uuid4().hex if conflict or not ident else ident,
                   "scope": scope, "title": title + (" (recovered copy)" if conflict else ""),
                   "graph": copy.deepcopy(graph), "revision": 1 if conflict or not current else current["revision"] + 1,
                   "updated_at": time.time()}
            self.put("workflow", row)
        if conflict:
            raise Conflict("This workflow changed elsewhere. Your edits were saved as a recoverable copy.", row)
        return row

    def submit(self, principal: dict, workflow: dict, graph: dict, request: dict) -> tuple[dict, bool]:
        outputs, key, event = request["outputs"], request["key"], request.get("event")
        if not isinstance(key, str) or not key.strip() or len(key) > 256:
            raise ValueError("A submission identity is required.")
        fingerprint = digest({"graph": graph, "workflow": workflow["id"],
                              "revision": workflow["revision"], "outputs": sorted(outputs), "event": event})
        ident = self.run_id(principal, key)
        with self.lock:
            if self.runs.exists(ident):
                if self.runs.submission(ident) != fingerprint:
                    raise Conflict("This submission identity already names a different experiment.")
                return self.get("run", ident, principal["scope"]), False
            row = {"id": ident, "scope": principal["scope"],
                   "principal": copy.deepcopy(principal), "workflow_id": workflow["id"],
                   "revision": workflow["revision"], "graph": copy.deepcopy(graph),
                   "output_nodes": outputs, "state": "queued", "created_at": time.time(),
                   "nodes": {node["id"]: {"state": "pending", "outputs": {}}
                             for node in graph["nodes"]}}
            if event is not None:
                row["event"] = copy.deepcopy(event)
            return self.runs.save(row, submission=fingerprint), True
