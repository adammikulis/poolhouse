"""The phone's own page is answered by the daemon on the phone: its `fetch()` calls under `/ui/` go to the app
(`app/poolhouse-phone/src/shim.js`, run here in a real browser), and the app's own code (`app/src-tauri/src/phone_page.rs`) signs in to a
real daemon with a launch ticket, keeps the session to itself, and gives a program that cannot prove it is that daemon neither the launch
secret nor what a person typed."""

from __future__ import annotations

import base64
import os
import subprocess
import time
from pathlib import Path

import pytest
from app_kit import app_tests_binary, macos_only  # noqa: F401
from native_cargo import communicate, testnode

from poolhouse import caller
from poolhouse.platform import start_process
from tests.kit.daemon import Serving

pytestmark = pytest.mark.slow

SHIM = Path(__file__).resolve().parents[1] / "app" / "poolhouse-phone" / "src" / "shim.js"
BRIDGE = """
window.__asked = [];
window.__TAURI__ = { core: {
  Channel: class { onmessage() {} },
  invoke: async (command, args) => {
    window.__asked.push([command, args.method, args.path, args.body]);
    setTimeout(() => {
      args.channel.onmessage({ data: btoa('{"name":') });
      args.channel.onmessage({ data: btoa('"phone"}'), end: true });
    }, 0);
    return { status: 200, headers: { "content-type": "application/json" } };
  },
} };
"""
"""The app's side of the page's bridge: it writes down what it was asked and answers in two streamed parts."""


def app_test(binary, tmp_path, selector: str, **environment) -> str:
    """One of the app's own tests, as the app of no agent: what it printed."""
    isolated = tmp_path / "home"
    isolated.mkdir(exist_ok=True)
    env = {name: value for name, value in os.environ.items() if name not in caller.AGENT_MARKERS}
    env.update(HOME=str(isolated), TMPDIR=str(tmp_path), POOLHOUSE_HOME=str(tmp_path / "state"), **environment)
    child = start_process([str(binary), selector, "--nocapture", "--test-threads=1"], cwd=tmp_path, env=env,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    stdout, stderr = communicate(child, time.monotonic() + testnode.BUILD_TIMEOUT_S)
    assert child.returncode == 0 and "running 0 tests" not in stdout, stdout + stderr
    return stdout


@macos_only
@pytest.mark.timeout(120, func_only=True)
def test_the_page_of_a_phone_is_signed_in_and_answered_by_its_daemon(tmp_path, app_tests_binary):  # noqa: F811
    machine = Serving(tmp_path / "ui", secure=False)
    machine.ui.root = machine.files.parent  # where the daemon keeps the secret it proves itself with
    machine.ui.signed_only = True  # as a phone's daemon is
    try:
        said = app_test(app_tests_binary, tmp_path, "phone_page::tests", DEV_TEST_PHONE_ROOT=str(machine.files.parent))
        assert "test result: ok. 5 passed" in said, said
        first, second = (next(line for line in said.splitlines() if f"{turn}=" in line) for turn in ("first", "second"))
        for line in (first, second):
            assert "=200 " in line and '"name"' in line and "set-cookie" not in line, line
        assert [row["event"] for row in machine.rows].count("launch.ticket") == 1, "one session serves every request"
    finally:
        machine.close()


def test_what_the_phones_page_asks_under_ui_goes_to_the_app_and_the_rest_to_the_webview(browser):
    page = browser.new_page()
    try:
        page.route("http://tauri.localhost/**", lambda route: route.fulfill(content_type="text/html", body="from the webview"))
        page.add_init_script(BRIDGE)
        page.add_init_script(path=str(SHIM))
        page.goto("http://tauri.localhost/")
        said = page.evaluate("""async () => {
            const daemon = await (await fetch('/ui/pool?at=1', { method: 'POST', body: 'code' })).text();
            const own = await (await fetch('/ui-is-not-this')).text();
            return { daemon, own, asked: window.__asked };
        }""")
    finally:
        page.close()
    assert said["daemon"] == '{"name":"phone"}' and said["own"] == "from the webview"
    assert said["asked"] == [["node_fetch", "POST", "/ui/pool?at=1", base64.b64encode(b"code").decode()]]
