"""A native subprocess fixture emitting the harness's documented JSONL contract."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

SESSION = "13d70164-3caa-4e17-9201-d57511fcab62"


def native_cli() -> None:
    request = sys.stdin.read()
    home = Path(os.environ["CODEX_HOME"])
    session = home / "sessions" / "fixture.json"
    if "resume" in sys.argv and not session.exists():
        raise RuntimeError("native session history was not restored")
    session.parent.mkdir(parents=True, exist_ok=True)
    session.write_text(request)
    print(json.dumps({"type": "thread.started", "thread_id": SESSION}), flush=True)
    print(json.dumps({"type": "item.completed", "item": {"type": "command_execution", "command": "inspect project", "status": "completed"}}), flush=True)
    if request == "wait until cancelled":
        import time
        time.sleep(120)
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "[CANNED RESPONSE, NOT A MODEL] Inspected: " + request}}), flush=True)
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 4}}), flush=True)


def fixture_worker(root, cid, conversation, prompt, execution) -> None:
    """PLUMBING ONLY: a native subprocess emits visibly marked canned JSONL events and runs in an isolated native configuration folder.
    This process is spawned, so the parent's monkeypatch does not reach it."""
    from poolhouse import coding, harnessid, inplace
    from poolhouse.workspace.coding_turns import worker
    program = Path(__file__).read_text(encoding="utf-8")

    def launch(model, role, project, **options):
        if prompt == "startup rejected":
            raise SystemExit(2)
        session = harnessid.invite(options["name"], Path(project), options["parent"], lambda text: None)
        try:
            native_home = Path(root) / "test-native-home"
            native_home.mkdir(parents=True, exist_ok=True)
            direct = inplace.Direct((sys.executable, "-I", "-c", program, *options["harness_args"]),
                                    {**os.environ, "CODEX_HOME": str(native_home)}, project)
            try:
                return options["run_codex"](direct)
            finally:
                direct.close()
        finally:
            session.revoke()
    coding.launch_coding_agent = launch
    worker(root, cid, conversation, prompt, execution)


if __name__ == "__main__":
    native_cli()
