"""Keeping a machine current without ever walking over what it is doing.

A published release is installed, or the process restarts onto the runtime selected for the machine, and one gate stands in
front of both. Nothing here leaves this machine. Every name is invented.
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from poolhouse.fleet import autostart, releases, updates

pytestmark = pytest.mark.usefixtures("loopback_net")

NEW = "2222222222222222222222222222222222222222"


@pytest.fixture(autouse=True)
def _installed(monkeypatch):
    monkeypatch.setattr(updates, "_installed_commit", lambda *_: NEW)


class TestNothingIsWalkedOver:
    """An update that killed a measurement halfway would be worse than waiting a day."""

    def test_a_measuring_machine_is_left_alone(self):
        assert updates.in_the_way(measuring=lambda: True) == "a benchmark is measuring"
        assert not updates.quiet(measuring=lambda: True)()

    def test_a_loaded_model_is_left_alone(self):
        assert updates.in_the_way(leases=lambda: True) == "a model is loaded"

    def test_a_running_job_is_left_alone(self):
        assert updates.in_the_way(jobs=lambda: True) == "a job is running"

    def test_an_idle_machine_is_free(self):
        gate = updates.quiet(jobs=lambda: False, measuring=lambda: False,
                             leases=lambda: False)
        assert gate() is True

    def test_a_check_that_raises_counts_as_busy(self):
        """Not being able to tell is not a reason to go ahead."""
        def broken() -> bool:
            raise OSError("the bench lock file is on a disk that went away")

        assert updates.in_the_way(measuring=broken)
        assert not updates.quiet(measuring=broken)()


class TestFollowingReleases:
    def test_a_newer_release_is_applied_and_restarted_once(self, monkeypatch, tmp_path):
        applied = []
        restarted = []
        monkeypatch.setattr(releases, "apply_if_newer",
                            lambda **kwargs: (applied.append(1), {"installed": True,
                                                         "version": "9.9.9",
                                                         "restarted": bool(kwargs["restart"]())})[1])
        thread = releases.watch(
            wanted=lambda: True,
            idle=lambda: True,
            restart=lambda: (restarted.append(1), 'relaunched')[1],
            first_after_s=0.0,
            every=0.01,
        )
        thread.join(timeout=5)

        assert applied == [1], "it applied the release more than once"
        assert restarted == [1], "the restart seam was not called exactly once"
        assert not thread.is_alive(), "the loop kept running after handing over"

    def test_a_busy_machine_is_not_updated(self, monkeypatch):
        tried = threading.Event()
        monkeypatch.setattr(releases, "apply_if_newer",
                            lambda **kwargs: (tried.set(), {"installed": False})[1])
        thread = releases.watch(
            wanted=lambda: True,
            idle=lambda: False,
            restart=lambda: '',
            first_after_s=0.0,
            rounds=3,
            every=0.01,
        )
        thread.join(timeout=5)
        assert not tried.is_set(), "it updated a machine that was working"

    def test_the_whole_install_is_replaced_not_only_the_running_binary(self, tmp_path):
        """The daemon and the CLI come out of one zip; replacing one leaves the other
        a version behind, which is a bug that costs an afternoon to find."""
        import zipfile

        here = tmp_path / "bin"
        here.mkdir()
        (here / "poolhouse-headless").write_text("old daemon")
        (here / "poolhouse").write_text("old cli")
        archive = tmp_path / "release.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("poolhouse-headless", "new daemon")
            zf.writestr("poolhouse", "new cli")

        releases.install(archive, app_path=here / "poolhouse-headless")

        assert (here / "poolhouse-headless").read_text() == "new daemon"
        assert (here / "poolhouse").read_text() == "new cli"

    def test_nothing_new_is_put_on_a_machine_that_had_not_got_it(self, tmp_path):
        import zipfile

        here = tmp_path / "bin"
        here.mkdir()
        (here / "poolhouse-headless").write_text("old")
        archive = tmp_path / "release.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("poolhouse-headless", "new")
            zf.writestr("poolhouse", "a window they never installed")

        releases.install(archive, app_path=here / "poolhouse-headless")
        assert not (here / "poolhouse").exists()


class TestWhatThisMachineSays:
    """`LAST` is one dict per process, written by whichever loop is running, so these
    give it a fresh one rather than reading whatever another test left in it."""

    @pytest.fixture(autouse=True)
    def _own_state(self, monkeypatch):
        monkeypatch.setattr(updates, "LAST", {"tracking": "off", "checked_at": 0.0,
                                              "error": "", "commit": ""})

    def test_the_state_names_the_mode_and_when_it_last_looked(self):
        updates.note(tracking="releases", checked_at=1234.0, commit="abc1234", error="")
        said = updates.state()
        assert said["tracking"] == "releases"
        assert said["update_checked_at"] == 1234.0
        assert said["commit"] == NEW
        assert "version" in said

    def test_a_commit_nobody_can_date_is_zero_rather_than_a_guess(self, tmp_path):
        assert updates.commit_age_s("") == 0.0
        assert updates.commit_age_s("deadbee", checkout=tmp_path / "nowhere") == 0.0


class TestComingBackOnTheNewCode:
    def test_a_login_service_is_kicked_rather_than_re_execed(self, monkeypatch):
        monkeypatch.setattr(autostart.sys, "platform", "darwin")
        monkeypatch.setattr(autostart, "status", lambda: {"mode": "login", "paths": []})
        ran: list[list[str]] = []
        how = autostart.restart(run=lambda argv: (ran.append(argv), 0)[1],
                                reexec=lambda: pytest.fail("it re-execed under launchd"))
        assert how == "service"
        assert ran and ran[0][:2] == ["launchctl", "kickstart"]

    def test_a_daemon_started_by_hand_re_execs_itself(self, monkeypatch):
        monkeypatch.setattr(autostart, "status", lambda: {"mode": "manual", "paths": []})
        done = []
        how = autostart.restart(run=lambda argv: 1, reexec=lambda: done.append(1))
        assert how == "exec" and done == [1]

    def test_windows_re_execs_because_a_logon_task_would_not_fire_again(self, monkeypatch):
        monkeypatch.setattr(autostart.sys, "platform", "win32")
        monkeypatch.setattr(autostart, "status", lambda: {"mode": "login", "paths": []})
        done = []
        autostart.restart(run=lambda argv: 0, reexec=lambda: done.append(1))
        assert done == [1]

    def test_a_bundle_relaunches_itself_and_asks_autostart_for_nothing(self, monkeypatch):
        monkeypatch.setattr(updates, "relaunch", lambda: True)
        monkeypatch.setattr(autostart, "restart",
                            lambda **k: pytest.fail("it asked the service to restart too"))
        assert updates.restart_after_update() == "relaunched"


class TestWhatIsFetchedAndFrom:
    def test_an_asset_with_no_digest_is_refused_before_anything_is_fetched(self, tmp_path):
        asset = {"name": "app.zip", "browser_download_url": "http://127.0.0.1:9/app.zip",
                 "size": 3}
        with pytest.raises(releases.UpdateError, match="digest"):
            releases.download(asset, tmp_path)
        assert not list(tmp_path.iterdir())

    @pytest.mark.parametrize("name", ["../app.zip", "/etc/cron.d/x", "a/b.zip", "nul.zip",
                                      "..", ""])
    def test_an_asset_name_that_is_not_one_plain_file_name_is_refused(self, tmp_path, name):
        asset = {"name": name, "browser_download_url": "http://127.0.0.1:9/x",
                 "digest": "sha256:" + "0" * 64}
        with pytest.raises(releases.UpdateError, match="file name"):
            releases.download(asset, tmp_path / "in")
        assert not (tmp_path.parent / "app.zip").exists()

    def test_a_download_that_does_not_match_its_digest_is_discarded(self, tmp_path):
        import hashlib
        import http.server
        import io
        import threading
        import zipfile

        made = io.BytesIO()
        with zipfile.ZipFile(made, "w") as archive:
            archive.writestr("payload.txt", "payload")
        body = made.getvalue()

        class Serves(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        from poolhouse.http import Server

        srv = Server(("127.0.0.1", 0), Serves)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}/app.zip"
            good = {"name": "app.zip", "browser_download_url": url, "size": len(body),
                    "digest": "sha256:" + hashlib.sha256(body).hexdigest()}
            assert releases.download(good, tmp_path / "ok").read_bytes() == body
            assert (tmp_path / "ok" / "app.zip.provenance.json").is_file()
            bad = {**good, "digest": "sha256:" + "0" * 64}
            with pytest.raises(releases.UpdateError, match="does not match"):
                releases.download(bad, tmp_path / "bad")
            assert not list((tmp_path / "bad").iterdir())
        finally:
            srv.shutdown()

    def test_a_release_zip_that_would_write_outside_the_install_is_refused(self, tmp_path):
        import zipfile

        archive = tmp_path / "evil.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("poolhouse", "fine")
            zf.writestr("../../escaped", "bad")
        target = tmp_path / "app" / "poolhouse"
        target.parent.mkdir()
        target.write_text("old")
        with pytest.raises(releases.UpdateError, match="refusing"):
            releases.install(archive, app_path=target)
        assert target.read_text() == "old" and not (tmp_path / "escaped").exists()


class TestACopyTheWindowsInstallerPutThere:
    """The installer put the window, the daemon and the uninstaller in one folder, so an update runs the next installer."""

    @pytest.fixture
    def installed(self, tmp_path, monkeypatch):
        import zipfile

        monkeypatch.setattr(updates, "_SETUP", [])
        here = tmp_path / "Poolhouse"
        here.mkdir()
        (here / "poolhouse-headless.exe").write_text("old daemon")
        archive = tmp_path / "release.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("Poolhouse_9.9.9_x64-setup.exe", "new installer")
            zf.writestr("poolhouse-headless.exe", "new daemon")
        return here, archive

    def test_the_release_installer_replaces_the_window_and_the_daemon_together(self, installed, monkeypatch):
        here, archive = installed
        (here / "uninstall.exe").write_text("uninstaller")

        releases.install(archive, app_path=here / "poolhouse-headless.exe")

        assert (here / "poolhouse-headless.exe").read_text() == "old daemon", "the installer replaces it, not the update"
        monkeypatch.setattr(updates, "running_path", lambda: here / "poolhouse-headless.exe")
        ran, done = [], threading.Event()
        monkeypatch.setattr(updates.subprocess, "Popen", lambda argv, **kwargs: ran.append((argv, kwargs)) or done.set())
        monkeypatch.setattr(updates, "reap_in_background", lambda process: None)
        assert updates.relaunch(delay_s=0.0, stop=False)
        assert done.wait(5)
        (argv, kwargs), = ran
        assert argv[1:] == ["/S", "/UPDATE", "/R"]
        assert Path(argv[0]).name == "Poolhouse_9.9.9_x64-setup.exe" and Path(argv[0]).read_text() == "new installer"
        assert kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"

    def test_a_copy_no_installer_put_there_is_replaced_file_for_file(self, installed):
        here, archive = installed

        releases.install(archive, app_path=here / "poolhouse-headless.exe")

        assert (here / "poolhouse-headless.exe").read_text() == "new daemon"
        assert updates._SETUP == []


def test_a_restarted_bundle_unpacks_for_itself(monkeypatch, tmp_path):
    """The folder a frozen program runs from is removed when it exits, so what it starts must not share it."""
    monkeypatch.setenv("_PYI_APPLICATION_HOME_DIR", str(tmp_path))
    monkeypatch.setattr(updates, "_SETUP", [])
    monkeypatch.setattr(updates, "running_path", lambda: tmp_path / "poolhouse-headless")
    ran, done = [], threading.Event()
    monkeypatch.setattr(updates.subprocess, "Popen", lambda argv, **kwargs: ran.append(kwargs) or done.set())
    monkeypatch.setattr(updates, "reap_in_background", lambda process: None)
    assert updates.relaunch(delay_s=0.0, stop=False)
    assert done.wait(5)
    assert ran[0]["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    assert "_PYI_APPLICATION_HOME_DIR" not in ran[0]["env"]
