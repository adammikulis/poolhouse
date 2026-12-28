"""The web interface, against a real daemon on a real socket.

The dangerous route here is first-run setup: a daemon that has not joined a pool has
no credential to check, and the setup route can create one -- so whoever reaches it first
owns the machine. Those guards are the bulk of what is tested, and they are tested by
making real TLS requests on loopback with a simulated kernel-supplied remote client.
"""

from __future__ import annotations

import sys
import time
import urllib.error
from pathlib import Path

import pytest

from poolhouse.fleet.session import Sessions, Throttle, parse_cookie
from poolhouse.fleet.ui import UI, asset_bytes
from tests.kit.daemon import (  # noqa: F401  (a fixture: the settings view does not ask GitHub)
    Serving,
    no_release_lookup,
)
from tests.remote_client_support import REMOTE_ADDRESS


@pytest.fixture
def signed_in(serving):
    """The daemon and the cookie of a window that signed in."""
    _, _, headers = serving.ticket_session()
    return serving, headers["Set-Cookie"].split(";")[0]


# -- assets --------------------------------------------------------------
class TestAssets:
    def test_the_stylesheet_ships_with_the_package(self):
        assert asset_bytes("style.css") is not None, "style.css is missing from web/"

    def test_every_component_the_page_lists_is_on_disk(self):
        from poolhouse.fleet.page import COMPONENTS, COMPONENTS_DIR, MODULES, components

        assert components(), "the page contains no components"
        for name in (*COMPONENTS, *MODULES):
            assert (COMPONENTS_DIR / f"{name}.html").is_file(), f"{name} is missing"

    def test_every_component_defines_the_element_the_shell_holds(self):
        from poolhouse.fleet.page import COMPONENTS, COMPONENTS_DIR, WEB

        shell = (WEB / "shell.html").read_text(encoding="utf-8")
        for name in COMPONENTS:
            if f"<{name}" not in shell:
                continue
            text = (COMPONENTS_DIR / f"{name}.html").read_text(encoding="utf-8")
            assert f"customElements.define('{name}'" in text \
                or f'customElements.define("{name}"' in text, \
                f"{name}.html defines no <{name}>"

    def test_shared_modules_load_before_consumers_without_custom_elements(self):
        from poolhouse.fleet.page import COMPONENTS, FIT_ONLY, MODULES, components

        parts = components()
        names = [part.name for part in parts]
        for name, consumers in MODULES.items():
            assert name not in COMPONENTS
            assert names.count(name) == 1
            module = next(part for part in parts if part.name == name).read()
            assert not module.templates
            assert "customElements.define" not in module.script
            assert all(names.index(name) < names.index(consumer) for consumer in consumers)
        assert not set(MODULES) & {part.name for part in components(FIT_ONLY)}

    def test_every_asset_the_page_asks_for_exists(self):
        """A stylesheet that 404s is a UI that looks broken rather than one that is."""
        import re

        from poolhouse.fleet.page import render

        html = render()
        refs = re.findall(r'(?:src|href)="/ui/static/([^"]+)"', html)
        assert refs, "a page that references nothing would pass the loop below"
        for ref in refs:
            assert asset_bytes(ref) is not None, f"the page references missing {ref}"

    def test_every_screen_the_wizard_moves_to_is_defined(self):
        """node --check parses the file; it does not notice a screen that is gone."""
        import re

        from poolhouse.fleet.page import COMPONENTS_DIR

        js = (COMPONENTS_DIR / "first-run.html").read_text(encoding="utf-8")
        defined = set(re.findall(r"^    (?:async )?(\w+)\(", js, re.M))
        called = set(re.findall(r"this\.(\w+Step)\(", js))
        assert called, "the wizard moves to no screen at all"
        assert called <= defined, f"screens that are gone: {sorted(called - defined)}"

    def test_an_asset_that_was_not_shipped_is_not_served(self, serving):
        status, _, _ = serving.call("/ui/static/../daemon.py")
        assert status == 404

    def test_the_page_is_served_as_html_exactly_once(self, serving):
        """Two Content-Type headers and a browser takes the first, so an HTML page
        announced second arrives as a download rather than a page."""
        status, _, headers = serving.call("/ui/")
        assert status == 200
        assert headers["Content-Type"] == "text/html; charset=utf-8"


# -- the setup guard -----------------------------------------------------
@pytest.mark.redteam
class TestFirstRunIsNotUpForGrabs:
    def test_a_fresh_daemon_says_it_needs_setting_up(self, serving):
        status, body, _ = serving.call("/ui/setup")
        assert status == 200 and body["needs_setup"] is True

    def test_setup_works_from_the_machine_itself(self, serving):
        status, body, _ = serving.call("/ui/setup/prefs", method="POST", body={})
        assert status == 200, body
        assert body["applied"] == []

    def test_setup_is_refused_from_another_machine(self, serving):
        """Whoever reaches an unfounded daemon first would own it. Being on the LAN is
        not enough; you have to be on the box, or use ssh and the CLI."""
        status, body, _ = serving.call("/ui/setup/prefs", method="POST", body={}, host=REMOTE_ADDRESS)
        assert status == 403
        assert "ssh" in body["error"]

    def test_a_request_addressed_to_a_hostname_is_refused(self, serving):
        """DNS rebinding: a page anywhere can point a domain at 127.0.0.1 and POST to
        it. Loopback-only buys nothing without checking what it was addressed to."""
        status, body, _ = serving.call(
            "/ui/setup/prefs", method="POST", body={},
            headers={"Host": f"evil.example.com:{serving.port}"})
        assert status == 403
        assert "hostname" in body["error"]

    def test_the_api_is_unreachable_without_the_ui_header(self, serving):
        """A cross-origin form, image or link cannot set a custom header without a
        preflight -- and the daemon answers no preflight."""
        status, body, _ = serving.call("/ui/setup", ui_header=False)
        assert status == 403 and "header" in body["error"]

    def test_a_setup_code_lets_a_headless_box_be_set_up_remotely(self, tmp_path):
        s = Serving(tmp_path, setup_token="abc123xyz")
        try:
            refused, _, _ = s.call("/ui/setup/prefs", method="POST", body={}, host=REMOTE_ADDRESS)
            assert refused == 403
            ok, body, _ = s.call("/ui/setup/prefs", method="POST", body={}, host=REMOTE_ADDRESS,
                                 headers={"X-Poolhouse-Setup": "abc123xyz"})
            assert ok == 200, body
        finally:
            s.close()


class TestNoSessionCrossesPlainHttp:
    def test_another_machine_is_refused_the_interface_when_it_would_be_plain_http(self, tmp_path):
        """A listener beyond this machine cannot be built without TLS, so no ticket can reach it."""
        plain = Serving(tmp_path, secure=False)
        try:
            for path, method in (("/ui/setup", "GET"), ("/ui/session", "POST")):
                with pytest.raises(ValueError, match="TLS or not at all"):
                    plain.call(path, method=method, body={"ticket": "t"}
                               if method == "POST" else None, host=REMOTE_ADDRESS)
                assert plain.lan_httpd is None
            assert plain.call("/ui/setup")[0] == 200
        finally:
            plain.close()

    def test_over_tls_the_same_request_reaches_the_sign_in(self, serving):
        status, _, headers = serving.ticket_session(host=REMOTE_ADDRESS)
        assert status == 200 and "Set-Cookie" in headers


# -- a machine in no pool ---------------------------------------------
class TestOnItsOwn:
    """Founding a pool is a person's decision. A machine whose pool nobody founded has nobody to
    sign in as, so it answers to itself and to nobody else."""

    def finished(self, serving):
        status, body, _ = serving.call("/ui/setup/done", method="POST")
        assert status == 200, body
        return body

    def test_the_wizard_is_not_shown_again_once_it_is_finished(self, serving):
        assert serving.call("/ui/setup")[1]["needs_setup"] is True
        assert self.finished(serving)["needs_setup"] is False
        assert serving.call("/ui/setup")[1]["needs_setup"] is False

    def test_finishing_is_remembered_between_runs(self, serving):
        from poolhouse.fleet.settings import Settings

        self.finished(serving)
        assert Settings.load(serving.ui.settings_path).setup_done is True

    def test_the_pool_screen_counts_the_machine_it_is_running_on(self, serving):
        """A machine in a pool of one is still a machine, with slots and a card.
        Counting only the other services showed it '0 machines'."""
        self.finished(serving)

        status, body, _ = serving.call("/ui/fleet")

        assert status == 200, body
        assert [row["name"] for row in body["members"]] == [serving.ui.name]
        assert body["members"][0]["is_self"] is True
        assert body["members"][0]["slots"] == 1
        assert body["members"][0]["device"]["cpus"] == 8

    def test_there_is_no_sign_in_to_ask_for(self, serving):
        assert serving.call("/ui/setup")[1]["needs_sign_in"] is False

    def test_the_machine_itself_gets_in_without_signing_in(self, serving):
        self.finished(serving)
        status, body, _ = serving.call("/ui/settings")
        assert status == 200, body

    def test_nobody_else_does(self, serving):
        self.finished(serving)
        status, body, _ = serving.call("/ui/settings", host=REMOTE_ADDRESS)
        assert status == 403
        assert "ssh" in body["error"]

    def test_a_page_pointing_a_domain_at_loopback_does_not(self, serving):
        self.finished(serving)
        status, body, _ = serving.call(
            "/ui/settings", headers={"Host": f"evil.example.com:{serving.port}"})
        assert status == 403
        assert "hostname" in body["error"]

    def test_finishing_is_refused_from_another_machine(self, serving):
        status, _body, _ = serving.call("/ui/setup/done", method="POST",
                                        host=REMOTE_ADDRESS)
        assert status == 403
        assert serving.call("/ui/setup")[1]["needs_setup"] is True

# -- signing in ----------------------------------------------------------
class TestSignIn:
    def test_a_launch_ticket_signs_you_in(self, serving):
        status, body, headers = serving.ticket_session()
        assert status == 200 and body["signed_in"]
        assert "HttpOnly" in headers["Set-Cookie"]
        assert "SameSite=Strict" in headers["Set-Cookie"]

    @pytest.mark.redteam
    def test_a_wrong_ticket_does_not(self, serving):
        status, _, _ = serving.call("/ui/session", method="POST", body={"ticket": "not-a-ticket"})
        assert status == 401

    @pytest.mark.redteam
    def test_persistent_guessing_is_slowed_down(self, serving):
        for _ in range(6):
            status, body, _ = serving.call("/ui/session", method="POST", body={"ticket": "nope-nope-nope"})
        assert status == 429
        assert "0s" not in body["error"], "refusing while saying 'wait 0s' reads as a bug"

    @pytest.mark.redteam
    def test_launch_ticket_is_consumed_once(self, serving):
        _, _, headers = serving.ticket_session()
        cookie = headers['Set-Cookie'].split(';')[0]
        status, body, headers = serving.call('/ui/launch-ticket', method='POST', cookie=cookie)
        assert status == 200 and headers['Cache-Control'] == 'no-store'
        assert serving.call('/ui/launch-ticket', method='POST', cookie=cookie, ui_header=False)[0] == 403
        assert serving.call('/ui/launch-ticket', method='POST', cookie=cookie, headers={'Host': 'foreign.example'})[0] == 403
        ticket = body['ticket']
        status, body, _ = serving.call('/ui/session', method='POST', body={'ticket': ticket})
        assert status == 200 and body['signed_in']
        status, _, _ = serving.call('/ui/session', method='POST', body={'ticket': ticket})
        assert status == 401
        assert serving.call('/ui/launch-ticket', cookie=cookie)[0] == 405

    def test_browser_launch_exchanges_ticket_and_removes_address_credential(self, serving):
        playwright = pytest.importorskip('playwright.sync_api')
        _, _, headers = serving.ticket_session()
        cookie = headers['Set-Cookie'].split(';')[0]
        _, body, _ = serving.call('/ui/launch-ticket', method='POST', cookie=cookie)
        with playwright.sync_playwright() as driver:
            browser = driver.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(f'http://127.0.0.1:{serving.port}/ui/?launch_ticket={body["ticket"]}#jobs')
            page.wait_for_function("() => !location.search.includes('launch_ticket')")
            page.wait_for_function("() => document.cookie !== undefined && window.fleetModel !== undefined")
            status = page.evaluate("async () => (await fetch('/ui/session',{headers:{'X-Poolhouse-UI':'1'}})).json()")
            assert status['signed_in']
            assert page.url.endswith('#jobs')
            browser.close()

    def test_signing_out_ends_the_session(self, serving):
        _, _, headers = serving.ticket_session()
        cookie = headers["Set-Cookie"].split(";")[0]
        assert serving.call("/ui/session", cookie=cookie)[1]["signed_in"] is True
        serving.call("/ui/session", method="DELETE", cookie=cookie)
        assert serving.call("/ui/session", cookie=cookie)[1]["signed_in"] is False

    def test_the_ui_cookie_does_not_work_on_the_job_api(self, serving):
        """The cookie is scoped to /ui. A browser session must not become a bearer
        credential for the route that runs commands."""
        _, _, headers = serving.ticket_session()
        cookie = headers["Set-Cookie"].split(";")[0]
        status, _, _ = serving.call("/jobs", cookie=cookie)
        assert status == 401


# -- sessions and throttle, without a socket -----------------------------
class TestSessions:
    def test_a_session_expires(self):
        s = Sessions(ttl_s=-1)
        assert s.get(s.open().sid) is None

    def test_a_ticket_is_single_use(self):
        s = Sessions()
        ticket, _ = s.mint_ticket()
        assert s.spend_ticket(ticket)
        assert not s.spend_ticket(ticket)

    def test_a_restart_forgets_every_session(self):
        """In memory on purpose: a credential persisted to save people a login is one
        that outlives the process holding it, on a box that runs what it is sent."""
        old = Sessions()
        sid = old.open().sid
        assert Sessions().get(sid) is None

    def test_a_cookie_value_is_read_out_of_a_real_header(self):
        assert parse_cookie("other=1; poolhouse_ui=abc; x=2") == "abc"
        assert parse_cookie("nothing=here") == ""


class TestThrottle:
    def test_early_mistakes_cost_nothing(self):
        t = Throttle(free_attempts=3)
        for _ in range(3):
            t.failed("1.2.3.4")
        assert t.blocked_for("1.2.3.4") == 0

    def test_then_the_delay_grows(self):
        t = Throttle(free_attempts=3)
        for _ in range(5):
            t.failed("1.2.3.4")
        first = t.blocked_for("1.2.3.4")
        t.failed("1.2.3.4")
        assert t.blocked_for("1.2.3.4") > first

    def test_a_delay_is_never_reported_as_zero(self):
        t = Throttle(free_attempts=0, base_backoff_s=0.01)
        t.failed("1.2.3.4")
        assert t.blocked_for("1.2.3.4") >= 1.0

    def test_success_clears_it(self):
        t = Throttle(free_attempts=0)
        t.failed("1.2.3.4")
        t.succeeded("1.2.3.4")
        assert t.blocked_for("1.2.3.4") == 0
        assert t.acquire()

    def test_one_derivation_at_a_time(self):
        """scrypt is ~32MB a call on an unauthenticated route; a sign-in waits for the one running."""
        t = Throttle(slots=1, wait_s=0.05)
        assert t.acquire()
        assert not t.acquire(), "a second derivation ran concurrently"
        t.release()


class TestPreferences:
    """The wizard's settings step: suggested from the machine, applied live."""

    def test_availability_suggestions_do_not_assign_a_device_role(self):
        from poolhouse.fleet.settings import suggest

        assert set(suggest()) == {"autostart", "work_hours", "on_paused"}

    def test_no_machine_is_offered_more_than_one_job_at_a_time(self):
        """Two jobs on one card contend for memory and both get slower, with nothing
        in the logs to say so."""
        from poolhouse.fleet.settings import suggest

        offered = suggest()
        assert offered, "suggesting nothing at all would pass the line below"
        assert "slots" not in offered

    def test_every_suggestion_carries_a_reason(self):
        from poolhouse.fleet.settings import suggest

        offered = suggest()
        assert offered, "suggesting nothing at all would pass the loop below"
        for key, s in offered.items():
            if key == "work_hours" and not s.value:
                continue
            assert s.why, f"{key} was pre-selected with no reason shown"

    def test_settings_survive_a_restart(self, tmp_path):
        from poolhouse.fleet.settings import Settings

        Settings(slots=6, labels=["lab-a"], on_paused="finish").save(tmp_path / "s.json")
        back = Settings.load(tmp_path / "s.json")

        assert back.slots == 6 and back.labels == ["lab-a"]
        assert back.on_paused == "finish"

    def test_a_corrupt_settings_file_costs_preferences_not_the_daemon(self, tmp_path):
        from poolhouse.fleet.settings import Settings

        (tmp_path / "s.json").write_text("{ not json")
        assert Settings.load(tmp_path / "s.json").slots == 1

    def test_the_suggestions_describe_the_machine_asking(self, serving):
        status, body, _ = serving.call("/ui/setup/suggest")
        assert status == 200
        assert "machine" in body and "suggest" in body
        assert "labels" not in body["suggest"]

    def test_a_ui_body_over_the_most_taken_is_refused_not_waited_for(self, serving):
        from poolhouse.http import MOST_BODY

        _, _, headers = serving.ticket_session()
        cookie = headers["Set-Cookie"].split(";")[0]

        status, body, _ = serving.call("/ui/setup/prefs", method="POST", cookie=cookie, body={"slots": 1},
                                       headers={"Content-Length": str(MOST_BODY + 1)})

        assert status == 413 and "most taken" in body["error"], (status, body)

    def test_asking_for_more_jobs_leaves_it_at_one(self, serving):
        _, _, headers = serving.ticket_session()
        cookie = headers["Set-Cookie"].split(";")[0]

        status, body, _ = serving.call("/ui/setup/prefs", method="POST", cookie=cookie,
                                      body={"slots": 4,
                                            "autostart": "manual"})

        assert status == 200, body
        assert serving.runner.slots == 1
        assert serving.call("/health")[1]["slots"] == 1

    def test_the_name_the_wizard_asked_for_reaches_the_machine(self, serving, tmp_path):
        from poolhouse.fleet.settings import Settings

        _, _, headers = serving.ticket_session()
        cookie = headers["Set-Cookie"].split(";")[0]
        serving.ui.settings_path = tmp_path / "named.json"
        renamed: list[str] = []
        serving.ui.rename = lambda called: (renamed.append(called), called)[1]

        status, body, _ = serving.call("/ui/setup/prefs", method="POST", cookie=cookie,
                                      body={"name": "  quillhaven  ",
                                            "autostart": "manual"})

        assert status == 200, body
        assert renamed == ["quillhaven"]
        assert serving.ui.name == "quillhaven"
        assert Settings.load(tmp_path / "named.json").name == "quillhaven"

    def test_repeated_wizard_hours_preserve_one_window_and_unrelated_availability(self, serving, tmp_path):
        from poolhouse.fleet.availability import Availability, parse_window
        old = parse_window("sat 10:00-12:00 # Existing reservation")
        serving.ui.schedule = Availability(windows=[old])
        serving.ui.schedule_path = tmp_path / "availability.json"
        status, result, headers = serving.ticket_session()
        assert status == 200, result
        cookie = headers["Set-Cookie"].split(";")[0]
        for spec in ["mon-fri 09:00-17:00", "mon-fri 09:00-17:00", "mon,tue,wed,thu,fri 09:00-17:00"]:
            status, result, _ = serving.call("/ui/setup/prefs", method="POST", cookie=cookie,
                                            body={"work_hours":True, "work_hours_spec":spec})
            assert status == 200 and not result.get("error"), result
        expected = [old, parse_window("mon-fri 09:00-17:00")]
        assert serving.ui.schedule.windows == expected
        assert Availability.load(serving.ui.schedule_path).windows == expected
        serving.call("/ui/setup/prefs", method="POST", cookie=cookie, body={"work_hours":False})
        assert serving.ui.schedule.windows == expected

    def test_a_blank_name_leaves_the_machine_called_what_it_was(self, serving):
        _, _, headers = serving.ticket_session()
        cookie = headers["Set-Cookie"].split(";")[0]
        before = serving.ui.name

        serving.call("/ui/setup/prefs", method="POST", cookie=cookie,
                    body={"name": "   ", "autostart": "manual"})

        assert serving.ui.name == before

    def test_saving_a_preference_does_not_interrupt_running_work(self, serving):
        _, _, headers = serving.ticket_session()
        cookie = headers["Set-Cookie"].split(";")[0]
        serving.call("/ui/setup/prefs", method="POST", cookie=cookie,
                    body={"slots": 4, "autostart": "manual"})
        serving.runner.submit("keep", [sys.executable, "-c", "import time;time.sleep(3)"],
                             cwd="")
        time.sleep(1.0)

        serving.call("/ui/setup/prefs", method="POST", cookie=cookie,
                    body={"slots": 1, "autostart": "manual"})

        assert serving.runner.status()["running"], "a running job was cut off by a setting"


class TestClosingTheWindow:
    """Asked once by the native window, then remembered if the box was left ticked."""

    WINDOW = Path(__file__).resolve().parent.parent / "app" / "src-tauri" / "src"

    def test_a_fresh_machine_has_no_saved_answer(self, tmp_path):
        from poolhouse.fleet.settings import Settings

        assert Settings.load(tmp_path / "settings.json").on_close == ""

    def test_the_answer_is_kept_where_the_daemon_reads_it(self, tmp_path):
        from poolhouse.fleet.settings import Settings

        path = tmp_path / "settings.json"
        Settings(on_close="background").save(path)
        assert Settings.load(path).on_close == "background"
        Settings(on_close="quit").save(path)
        assert Settings.load(path).on_close == "quit"

    def test_the_window_writes_the_same_field_into_the_same_file(self):
        source = (self.WINDOW / "settings.rs").read_text()
        assert '"settings.json"' in source
        assert '"on_close"' in source
        assert 'BACKGROUND: &str = "background"' in source
        assert 'QUIT: &str = "quit"' in source

    def test_the_window_asks_the_page_by_name(self):
        source = (self.WINDOW / "main.rs").read_text()
        assert "window.poolhouseAskOnClose && window.poolhouseAskOnClose()" in source

    def test_the_page_offers_the_question(self):
        """The native window calls this by name when the close button is clicked."""
        from poolhouse.fleet.page import render

        html = render()
        assert "poolhouseAskOnClose" in html
        assert 'invoke("close_choice", { mode, remember })' in html
        assert 'id="remember" checked="1"' in html, "the box must start ticked"

    def test_the_page_finds_no_window_in_a_browser(self):
        """The same page is served to a browser, where there is no bridge at all."""
        from poolhouse.fleet.page import render

        html = render()
        assert "window.__TAURI__ && window.__TAURI__.core" in html
        assert "if (!core || typeof core.invoke !== \"function\") return null;" in html
        assert "pywebview" not in html


class TestSettingsScreen:
    def test_it_reports_what_the_daemon_is_doing(self, signed_in):
        serving, cookie = signed_in
        status, body, _ = serving.call("/ui/settings", cookie=cookie)
        assert status == 200
        assert body["settings"]["slots"] == serving.runner.slots
        assert body["group"] is None, "the pool of one that no person founded has no name"
        assert "autostart" in body and "version" in body

    def test_the_settings_screen_cannot_raise_the_job_count(self, signed_in):
        from poolhouse.fleet.settings import Settings

        serving, cookie = signed_in
        serving.ui.settings.labels = ["lab-a"]
        serving.call("/ui/settings", method="POST", cookie=cookie,
                     body={"slots": 5, "autostart": "manual"})

        assert serving.runner.slots == 1
        assert serving.call("/health")[1]["slots"] == 1
        saved = Settings.load(serving.ui.settings_path)
        assert saved.slots == 1 and saved.labels == ["lab-a"]

    def test_the_close_preference_can_be_set_from_settings(self, signed_in):
        from poolhouse.fleet.settings import Settings

        serving, cookie = signed_in
        serving.call("/ui/settings", method="POST", cookie=cookie,
                     body={"on_close": "background", "autostart": "manual"})
        assert Settings.load(serving.ui.settings_path).on_close == "background"

    def test_automatic_updates_are_on_unless_turned_off(self, signed_in):
        from poolhouse.fleet.settings import Settings

        serving, cookie = signed_in
        assert Settings().auto_update is True
        serving.call("/ui/settings", method="POST", cookie=cookie,
                     body={"auto_update": False, "autostart": "manual"})
        assert Settings.load(serving.ui.settings_path).auto_update is False

    def test_getting_models_automatically_is_on_unless_turned_off(self, signed_in):
        from poolhouse.fleet.settings import Settings

        serving, cookie = signed_in
        assert Settings().autodownload_models is True
        serving.call("/ui/settings", method="POST", cookie=cookie,
                     body={"autodownload_models": False, "autostart": "manual"})
        assert Settings.load(serving.ui.settings_path).autodownload_models is False


class TestTheInterfaceAndTheDaemonAgree:
    """Every address the page calls must be one the daemon answers.

    A screen calling a route nobody wrote returns "no such route" and shows an empty
    panel; no Python test notices, because no Python test asks for that address.
    """

    def called_paths(self):
        import re

        from poolhouse.fleet.page import render

        source = render()
        # A literal followed by `+` is the start of an address being built, not an address.
        found = set(re.findall(r"""api\(\s*[`"']([^`"']+)[`"'](?!\s*\+)""", source))
        found |= set(re.findall(r"""fetch\(\s*[`"']([^`"']+)[`"'](?!\s*\+)""", source))
        # Only the path matters here. A query string carries template holes, and
        # any id will do for asking whether the route exists at all.
        cleaned = set()
        for pp in found:
            if not pp.startswith("/ui"):
                continue
            path = pp.split("?", 1)[0]
            placeholder = "a" * 32 if path.startswith("/ui/projects/") else "x"
            cleaned.add(re.sub(r"\$\{[^}]*\}", placeholder, path))
        return sorted(cleaned)

    @pytest.mark.slow

    def test_the_page_calls_nothing_the_daemon_does_not_answer(self, signed_in,
                                                              monkeypatch):

        serving, cookie = signed_in
        from poolhouse.fleet import catalogue as catalogue_mod
        from poolhouse.fleet.conversations import Conversations
        from poolhouse.fleet.models import Models
        serving.ui.conversations = Conversations(serving.files.parent / "chats")
        serving.ui.models = Models([serving.files], serving.files)
        # The bench routes read the bench's home; a probe of every route reads nothing real.
        monkeypatch.setenv("POOLHOUSE_BENCH_HOME", str(serving.files.parent / "bench"))

        # No hub: the popular route must still answer, and a test must not wait on
        # the internet to find out whether a route exists.
        def unreachable(*a, **k):
            raise urllib.error.URLError("no network in tests")

        monkeypatch.setattr(catalogue_mod, "_hub", unreachable)

        called = self.called_paths()
        assert "/ui/chat" in called and "/ui/models" in called, called

        missing = []
        for path in called:
            for method in ("GET", "POST"):
                status, body, _ = serving.call(path, method=method, cookie=cookie,
                                               body={} if method == "POST" else None)
                if status == 404 and body.get("error") == "no such route":
                    missing.append(f"{method} {path}")
        # A route may refuse a method; it may not be absent for both.
        both = [p for p in called
                if f"GET {p}" in missing and f"POST {p}" in missing]
        assert both == [], f"the page calls addresses nobody answers: {both}"



def test_every_components_script_parses(tmp_path):
    """A duplicate declaration anywhere in one component stops the whole page loading."""
    import shutil
    import subprocess

    from poolhouse.fleet.page import COMPONENTS, COMPONENTS_DIR, MODULES
    from poolhouse.ui import load

    node = shutil.which("node")
    if node is None:
        pytest.skip("no node to parse with")
    for name in (*COMPONENTS, *MODULES):
        script = load(COMPONENTS_DIR, [name])[0].read().script
        path = tmp_path / f"{name}.js"
        path.write_text(script, encoding="utf-8")
        done = subprocess.run([node, "--check", str(path)], capture_output=True, text=True)
        assert done.returncode == 0, f"{name}: {done.stderr[-400:]}"


class TestTheBenchOnThePage:
    """`UI.bench_state` is the bench half of `/ui/fleet`: what `python -m poolhouse.bench status` says."""

    def _ui(self, tmp_path):
        return UI(name="studio", gated=False)

    def test_an_idle_machine_reports_the_bench_with_nothing_measuring(self, tmp_path,
                                                                     monkeypatch):
        monkeypatch.setenv("POOLHOUSE_BENCH_HOME", str(tmp_path / "bench"))
        state = self._ui(tmp_path).bench_state()

        assert sorted(state) == ["available", "measuring", "text"]
        assert state["available"] is True
        assert state["measuring"] is None
        assert "nothing is measuring" in state["text"]

    def test_a_measurement_under_way_reaches_the_page_with_its_pid_and_argv(self, tmp_path,
                                                                           monkeypatch):
        import os

        from poolhouse.bench.underway import remember

        monkeypatch.setenv("POOLHOUSE_BENCH_HOME", str(tmp_path / "bench"))
        remember(["sweep", "--serve", "models/beacon.gguf"], pid=os.getpid(),
                 started="2026-09-05T10:00:00")
        state = self._ui(tmp_path).bench_state()

        assert state["available"] is True
        assert state["measuring"]["pid"] == os.getpid()
        assert state["measuring"]["argv"] == ["sweep", "--serve", "models/beacon.gguf"]
        assert "python -m poolhouse.bench sweep --serve models/beacon.gguf" in state["text"]
        assert str(os.getpid()) in state["text"]

    def test_an_install_without_the_bench_says_so_rather_than_breaking_the_page(
            self, tmp_path, monkeypatch):
        """A device-tier install has no `poolhouse.bench`. The page still wants the three
        keys, so the import failure is reported in the same shape as an answer."""
        import sys

        for name in ("poolhouse.bench.underway", "poolhouse.bench.progress"):
            monkeypatch.setitem(sys.modules, name, None)
        state = self._ui(tmp_path).bench_state()

        assert sorted(state) == ["available", "measuring", "text"]
        assert state["available"] is False
        assert state["measuring"] is None
        assert state["text"].startswith("the bench is not installed here: ")

    def test_the_fleet_view_carries_the_same_bench_state(self, tmp_path, monkeypatch):
        monkeypatch.setenv("POOLHOUSE_BENCH_HOME", str(tmp_path / "bench"))
        ui = self._ui(tmp_path)
        monkeypatch.setattr(ui, "members", lambda *a, **k: [])

        view = ui.fleet()
        assert view["bench"] == ui.bench_state()
        assert view["bench"]["available"] is True
