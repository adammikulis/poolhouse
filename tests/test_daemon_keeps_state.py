"""A daemon start removes nothing that is already on the device."""

from __future__ import annotations

from poolhouse.fleet import daemon

KEPT = (".poolhouse/jobs/one/job.json", ".poolhouse/workspace/boards/b/log.jsonl", ".poolhouse/backlog/one.toml",
        ".poolhouse/node/boards/b/log.jsonl", ".poolhouse/node/client/b/agent.token", ".ml-stack/traind/token",
        ".ml-stack/traind/chats/one.json")


def test_a_start_over_boards_and_jobs_with_no_mark_leaves_them_untouched(tmp_path, monkeypatch):
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / ".poolhouse"))
    for part in KEPT:
        path = tmp_path / part
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(part, encoding="utf-8")
    started = []

    class Runtime:
        """Plumbing only: stands in for the daemon past the start of its services."""

        def __init__(self, options):
            self.root = self.files_root = tmp_path / "served"

        def __getattr__(self, name):
            return lambda: started.append(name)

    monkeypatch.setattr(daemon, "DaemonRuntime", Runtime)
    monkeypatch.setattr(daemon, "name_process", lambda _name: None)

    daemon.serve(daemon.DaemonOptions())

    assert "run" in started
    assert {part: (tmp_path / part).read_text(encoding="utf-8") if (tmp_path / part).is_file() else None for part in KEPT} \
        == {part: part for part in KEPT}
