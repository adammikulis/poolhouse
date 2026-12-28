"""Updating the app: which release is newer, which download is this machine's, and what the watcher may interrupt."""

from __future__ import annotations

import sys
import threading
import time

import pytest

from poolhouse.fleet.ui import UI
from poolhouse.http import Server
from tests.kit.daemon import no_release_lookup  # noqa: F401  (a fixture: no test asks GitHub)


class TestUpdates:
    def test_versions_compare_numerically(self):
        from poolhouse.fleet.releases import Release

        r = Release(version="0.2.0", url="", notes="", assets=(), checked_at=0)
        assert r.newer_than("0.1.9")
        assert r.newer_than("v0.1.9")
        assert not r.newer_than("0.2.0")
        assert not r.newer_than("1.0.0")

    def test_two_digit_parts_do_not_sort_as_text(self):
        from poolhouse.fleet.releases import Release

        assert Release("0.10.0", "", "", (), 0).newer_than("0.9.0")

    def test_nothing_is_newer_than_a_version_nobody_knows(self):
        """A source tree used to report 0.0.0, so every release looked newer and the
        screen offered to move backwards onto the last tag."""
        from poolhouse.fleet.releases import Release

        older = Release("0.1.3", "", "", (), 0)
        assert older.newer_than("") is False
        assert older.newer_than("   ") is False
        assert older.newer_than("0.1.4") is False
        assert older.newer_than("0.1.2") is True

    def test_a_source_tree_reports_the_version_it_holds(self, monkeypatch):
        import tomllib
        from pathlib import Path as P

        from poolhouse.fleet import updates

        def no_metadata(*a, **k):
            raise LookupError("not installed")

        monkeypatch.setattr("importlib.metadata.version", no_metadata)
        monkeypatch.delenv("POOLHOUSE_VERSION", raising=False)

        got = updates.current_version()
        here = P(updates.__file__).resolve()
        pyproject = next(
            p / "pyproject.toml" for p in here.parents
            if (p / "pyproject.toml").is_file())
        want = tomllib.loads(pyproject.read_text())["project"]["version"]
        assert got == want, f"reported {got!r}, the checkout says {want!r}"

    def test_being_told_the_version_wins_over_guessing(self, monkeypatch):
        from poolhouse.fleet import updates

        def no_metadata(*a, **k):
            raise LookupError("not installed")

        monkeypatch.setattr("importlib.metadata.version", no_metadata)
        monkeypatch.setenv("POOLHOUSE_VERSION", "9.9.9")
        assert updates.current_version() == "9.9.9"

    def test_with_no_way_to_tell_it_says_nothing_rather_than_zero(self, monkeypatch):
        from poolhouse.fleet import updates

        def no_metadata(*a, **k):
            raise LookupError("not installed")

        monkeypatch.setattr("importlib.metadata.version", no_metadata)
        monkeypatch.delenv("POOLHOUSE_VERSION", raising=False)
        monkeypatch.setattr(updates, "_version_in_source", lambda: "")
        assert updates.current_version() == ""

    def test_the_download_for_this_machine_is_picked(self):
        from poolhouse.fleet.releases import Release, asset_for, platform_key

        key = platform_key()
        release = Release("9.9.9", "", "", (
            {"name": "poolhouse-somewhere-else.zip"},
            {"name": f"poolhouse-{key}.zip"},
        ), 0)
        assert asset_for(release)["name"] == f"poolhouse-{key}.zip"

    def test_a_download_named_after_its_release_is_still_picked(self):
        """v0.1.4 is out there looking for its next download by this name. The version
        went on the end so those copies keep updating."""
        from poolhouse.fleet.releases import Release, asset_for, platform_key

        key = platform_key()
        release = Release("9.9.9", "", "", (
            {"name": "install.sh"},
            {"name": f"poolhouse-{key}-v9.9.9.zip"},
        ), 0)
        assert asset_for(release)["name"] == f"poolhouse-{key}-v9.9.9.zip"

    def test_a_release_with_nothing_for_this_machine_returns_none(self):
        from poolhouse.fleet.releases import Release, asset_for

        assert asset_for(Release("9.9.9", "", "", ({"name": "source.tar.gz"},), 0)) is None

    def test_a_download_whose_digest_is_wrong_is_discarded(self, tmp_path, loopback_net):
        import http.server
        import threading

        from poolhouse.fleet.releases import UpdateError, download

        payload = b"not the right bytes"

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *a):
                pass

        srv = Server(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            asset = {"name": "x.zip", "size": len(payload),
                     "browser_download_url": f"http://127.0.0.1:{srv.server_address[1]}/x",
                     "digest": "sha256:" + "0" * 64}
            with pytest.raises(UpdateError, match="digest"):
                download(asset, tmp_path / "in")
            assert not list((tmp_path / "in").iterdir())
        finally:
            srv.shutdown()

    def test_an_archive_that_escapes_its_directory_is_refused(self, tmp_path):
        import zipfile

        from poolhouse.fleet.releases import UpdateError, install

        bad = tmp_path / "bad.zip"
        with zipfile.ZipFile(bad, "w") as zf:
            zf.writestr("../escaped.txt", "no")
        with pytest.raises(UpdateError, match="refusing"):
            install(bad, app_path=tmp_path / "app")

    def test_a_pip_install_is_told_to_update_with_pip(self, tmp_path):

        ui = UI(name="x", gated=False)
        got = ui.install_update()
        assert not got["ok"] and "pip" in got["error"]


class TestUpdatingItself:
    """auto_update was stored and shown and did nothing: no timer looked at it, and
    relaunch was written but never called."""

    def test_a_newer_release_is_put_on_and_the_copy_restarts(self, monkeypatch,
                                                             tmp_path):
        from poolhouse.fleet import releases, updates

        seen = {}
        monkeypatch.setattr(updates, "running_path", lambda: tmp_path / "poolhouse")
        monkeypatch.setattr(updates, "current_version", lambda: "0.1.0")
        monkeypatch.setattr(releases, "check", lambda **k: releases.Release(
            "0.2.0", "", "", ({"name": "poolhouse-macos-arm64.zip"},), 0))
        monkeypatch.setattr(releases, "asset_for", lambda r, key="": r.assets[0])
        monkeypatch.setattr(releases, "download_release",
                            lambda r, a, into, **k: tmp_path / "a.zip")
        monkeypatch.setattr(releases, "install", lambda a, **kwargs: seen.setdefault("put", a))

        got = releases.apply_if_newer()
        assert got == {"ok": True, "installed": True, "version": "0.2.0"}, got
        assert "put" in seen, "it never unpacked anything"

    def test_an_older_release_is_left_alone(self, monkeypatch, tmp_path):
        from poolhouse.fleet import releases, updates

        monkeypatch.setattr(updates, "running_path", lambda: tmp_path / "poolhouse")
        monkeypatch.setattr(updates, "current_version", lambda: "0.2.0")
        monkeypatch.setattr(releases, "check", lambda **k: releases.Release(
            "0.1.0", "", "", (), 0))

        def never(*a, **k):
            raise AssertionError("it tried to install an older release")

        monkeypatch.setattr(releases, "install", never)
        got = releases.apply_if_newer()
        assert got["installed"] is False

    def test_a_pip_install_is_told_to_use_pip(self, monkeypatch):
        from poolhouse.fleet import releases, updates

        monkeypatch.setattr(updates, "running_path", lambda: None)
        got = releases.apply_if_newer()
        assert got["installed"] is False
        assert "pip" in got["error"]

    def test_the_watcher_leaves_a_machine_that_is_working_alone(self, monkeypatch):
        """An update that killed a training run halfway would be worse than waiting.

        The loop swallows exceptions so a bad network does not stop it, so this
        counts the calls rather than raising inside it.
        """
        from poolhouse.fleet import releases

        tried = threading.Event()
        monkeypatch.setattr(releases, "apply_if_newer",
                            lambda **kwargs: (tried.set(), {"installed": False})[1])
        thread = releases.watch(
            wanted=lambda: True,
            idle=lambda: False,
            first_after_s=0.0,
            every=0.02,
        )
        time.sleep(0.4)
        assert not tried.is_set(), "it updated while a job was running"
        assert thread.is_alive()

    def test_the_watcher_does_nothing_when_it_is_turned_off(self, monkeypatch):
        from poolhouse.fleet import releases

        tried = threading.Event()
        monkeypatch.setattr(releases, "apply_if_newer",
                            lambda **kwargs: (tried.set(), {"installed": False})[1])
        releases.watch(
            wanted=lambda: False,
            idle=lambda: True,
            first_after_s=0.0,
            every=0.02,
        )
        time.sleep(0.4)
        assert not tried.is_set(), "it updated with the setting off"

    def test_an_idle_machine_with_the_setting_on_updates_and_restarts(self,
                                                                     monkeypatch):
        from poolhouse.fleet import releases, updates

        done = threading.Event()
        monkeypatch.setattr(releases, "apply_if_newer",
                            lambda **kwargs: {"ok": True, "installed": True, "version": "9.9.9",
                                              "restarted": bool(kwargs["restart"]())})
        monkeypatch.setattr(updates, "relaunch",
                            lambda **k: (done.set(), True)[1])
        releases.watch(
            wanted=lambda: True,
            idle=lambda: True,
            first_after_s=0.0,
            every=0.05,
        )
        assert done.wait(3.0), "it never restarted itself"

    def test_relaunch_says_no_when_this_is_not_a_bundle(self, monkeypatch):
        from poolhouse.fleet import updates

        monkeypatch.setattr(updates, "running_path", lambda: None)
        assert updates.relaunch() is False

    def test_relaunch_starts_the_replaced_copy(self, monkeypatch, tmp_path):
        from poolhouse.fleet import updates

        target = tmp_path / "poolhouse"
        target.write_text("#!/bin/sh\n")
        started = []
        real_popen = updates.subprocess.Popen

        def launch(argv, **options):
            """Record the launch and start a real child that exits at once, so the caller has a process to reap."""
            started.append(argv)
            return real_popen([sys.executable, "-c", "pass"], **options)

        monkeypatch.setattr(updates, "running_path", lambda: target)
        monkeypatch.setattr(updates.subprocess, "Popen", launch)

        assert updates.relaunch(delay_s=0.0, stop=False) is True
        for _ in range(40):
            if started:
                break
            time.sleep(0.05)
        assert started, "it never started the new copy"
        assert str(target) in " ".join(str(x) for x in started[0])
        reaper = next((t for t in threading.enumerate() if t.name.startswith("reap-")), None)
        if reaper is not None:
            reaper.join(timeout=10)
            assert not reaper.is_alive(), "the launched copy was never reaped"
