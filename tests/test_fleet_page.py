"""The fleet interface, driven in headless Chromium against a real daemon.

Each test opens the page the way a person does -- click the tab, type in the box, press
the button, read what came back -- against `tests.kit.daemon.Serving`, which is the daemon
on a real socket with the real routes behind it. Nothing here fakes a response.

Everything skips when Playwright or Chromium is unavailable. No test reads a data file:
the models, the conversations and the measurements are invented in ``tmp_path``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from extras import optional

pw = optional("playwright.sync_api")

#: Every test here launches headless Chromium and drives a real page.
pytestmark = [pytest.mark.slow, pytest.mark.needs("playwright.sync_api", reason="poolhouse[scrape]")]
pytest_plugins = ("testfarm_kit", "extras")  # the `node_binary` fixture the founded-pool tests use

from computers_kit import computers  # noqa: E402
from launch_support import hand_typed, sign_in  # noqa: E402
from rail import reach  # noqa: E402
from test_fleet_ui_founded import (  # noqa: E402, F401  (founded_node and governed are fixtures)
    founded_node,
    gated,
    governed,
)

from tests.kit.daemon import Serving  # noqa: E402

#: where each screen is reached from the workspace rail
RAIL = {"Chat": "#nav-tabs a[data-workspace='conversations']", "Studio": "#nav-tabs a[data-workspace='studio']",
        "Settings": "#nav-settings", "Pool": "#nav-tabs a[data-workspace='pool']"}

GIB = 1024 ** 3
ROOM = 96 * GIB


def open_models(page):
    """Open Models from Pool, the group it is in."""
    page.click("#nav-tabs a[data-workspace='pool']")
    page.click('#nav-context a[href="#models"]')


def sample_fits():
    """Two invented measurements: a small dense model and one with a fat cache."""
    from poolhouse.serve.fit import Fit

    return [
        Fit(model="thornfield-8B-Q4_K_M.gguf", weights=5 * GIB, compute=GIB, room=ROOM,
            per_token=32768, per_seq=8 * 1024 * 1024, cache_type="f16", build="a1b2c3d"),
        Fit(model="marrowgate-A3B-UD-Q4_K_XL.gguf", weights=60 * GIB, compute=2 * GIB,
            room=ROOM, per_token=4096, per_seq=0, cache_type="q8_0", build="a1b2c3d"),
    ]


@pytest.fixture(autouse=True)
def no_release_lookup(monkeypatch):
    """The settings view asks the daemon for the newest release; a test does not ask GitHub."""
    from poolhouse.fleet import releases

    def offline(*args, **kwargs):
        raise releases.UpdateError("no network in tests")

    monkeypatch.setattr(releases, "check", offline)


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    """A daemon with a model store, a chat store and somewhere to keep things."""
    import urllib.error

    from poolhouse.fleet import catalogue as catalogue_mod
    from poolhouse.fleet.conversations import Conversations
    from poolhouse.fleet.models import Models

    served = Serving(tmp_path)
    served.ui.root = tmp_path / "traind"
    served.ui.conversations = Conversations(tmp_path / "chats")
    served.ui.models = Models([served.files], served.files)

    # No hub: the popular list must still draw, and a test must not wait on the internet.
    def unreachable(*a, **k):
        raise urllib.error.URLError("no network in tests")

    monkeypatch.setattr(catalogue_mod, "_hub", unreachable)
    try:
        yield served
    finally:
        served.httpd.shutdown()
        served.httpd.server_close()


@pytest.fixture
def joined(daemon):
    """That daemon, finished with setup, with a session cookie for the browser."""
    daemon.cookie = sign_in(daemon)
    daemon.ui.setup_finished()
    return daemon


@pytest.fixture
def with_members(joined):
    """One invented machine in the pool, so the pool view has a card to draw.

    The route still assembles the answer; only the node's list of other devices is stood in for,
    because a test has no second machine.
    """
    from poolhouse.fleet import roster

    device = {"vendor": "nvidia", "cuda": True, "gpu": "Marrowgate 5000",
              "cpus": 16, "ram_gb": 64.0, "ram_used_gb": 20.0, "cpu_pct": 41.0,
              "vram_total_gb": 24.0, "vram_free_gb": 6.0, "gpu_util_pct": 88.0,
              "temp_c": 79.0, "clock_mhz": 2400, "power_w": 310.5,
              "throttled": True, "labels": ["train"], "speech": ["asr", "vad"],
              "models": [{"name": "thornfield-8B-Q4_K_M.gguf"}],
              "slots": 4, "free": 1, "queued": 2, "busy": False}
    row = {**roster.describe("greenhollow", "http://10.0.0.9:8770", "machine-green", device), "pools": ["home"]}
    joined.ui.members = lambda force=False: [row]
    return joined


@pytest.fixture
def open_page(browser):
    """Opens the interface in a fresh context; returns ``(page, errors)``."""
    contexts = []

    def _open(served, *, path="/ui/", cookie=""):
        base = f"http://127.0.0.1:{served.port}"
        path = "/ui/#pool" if cookie and path == "/ui/" else path  # a signed-in session lands on Chats
        ctx = browser.new_context(viewport={"width": 1400, "height": 950})
        contexts.append(ctx)
        if cookie:
            name, _, value = cookie.partition("=")
            ctx.add_cookies([{"name": name, "value": value, "url": base}])
        page = ctx.new_page()
        page.set_default_timeout(10_000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text)
                if m.type == "error" and "Failed to load resource" not in m.text else None)
        page.goto(base + path)
        return page, errors

    yield _open
    for ctx in contexts:
        ctx.close()


def connections(page):
    """Wait for the Pool tab's list of pools, at the top of Devices."""
    page.wait_for_selector("#pool-joined .row")


def open_capacity(page):
    page.click(RAIL["Pool"])
    page.click('#nav-context a[href="#fit"]')
    page.locator("#fit").scroll_into_view_if_needed()


# -- first run ---------------------------------------------------------------------------
class TestFirstRun:
    def test_a_machine_in_no_pool_opens_on_the_wizard(self, daemon, open_page):
        page, errors = open_page(daemon)
        page.get_by_role("heading", name="Welcome to Poolhouse", exact=True).wait_for()
        assert page.locator("#setup-device-name").input_value()
        assert not errors

    def test_naming_it_moves_directly_to_model_preparation(self, daemon, open_page):
        page, errors = open_page(daemon)
        page.fill("#setup-device-name", "quillhaven")
        page.get_by_role("button", name="Continue", exact=True).click()
        page.get_by_role("heading", name="Make this device ready", exact=True).wait_for()
        page.get_by_role("button", name="Set up models later", exact=True).wait_for()
        assert daemon.ui.name == "quillhaven"
        assert page.locator("#setup-invitation-only").count() == 0
        assert not errors

    def test_joining_another_pool_asks_for_an_address_and_a_code(self, daemon, open_page):
        page, errors = open_page(daemon)
        page.get_by_text("Join another pool", exact=True).click()
        page.wait_for_selector("#pool-join-host")
        join = page.get_by_role("button", name="Join that pool", exact=True)
        assert join.is_disabled()
        page.fill("#pool-join-host", "192.0.2.7")
        page.fill("#pool-join-code-in", "a code")
        assert join.is_enabled()
        assert not errors

    def test_an_open_pool_is_joined_with_a_fingerprint_instead_of_a_code(self, daemon, open_page):
        page, errors = open_page(daemon)
        page.get_by_text("Join another pool", exact=True).click()
        page.fill("#pool-join-host", "192.0.2.7")
        page.get_by_text("Join an open pool without a code", exact=True).click()
        join = page.get_by_role("button", name="Join that pool", exact=True)
        page.fill("#pool-join-fingerprint-in", "AB" * 32)
        assert join.is_enabled()
        page.fill("#pool-join-code-in", "a code")
        assert join.is_disabled(), "a code or a fingerprint, not both"
        page.fill("#pool-join-code-in", "")
        page.route("**/ui/pool/join", lambda route: route.fulfill(status=400, json={"error": "Fixture stops before joining"}))
        with page.expect_request("**/ui/pool/join") as sent:
            join.click()
        assert sent.value.post_data_json == {"host": "192.0.2.7", "fingerprint": "ab" * 32}
        assert not errors

    def test_a_pool_made_on_the_first_screen_is_shown_with_a_code_and_an_address(self, node_binary, monkeypatch, tmp_path, open_page):
        with computers(node_binary, monkeypatch, "127.0.0.1") as (a,):
            a.use()
            served = gated(Serving(tmp_path))  # as the app: a founded pool asks for the session the window holds
            try:
                page, errors = open_page(served)
                page.fill("#setup-device-name", "the desk computer")
                page.get_by_text("Join another pool", exact=True).click()
                page.fill("#pool-found-name", "home")
                page.get_by_role("button", name="Found this pool", exact=True).click()
                page.locator("#first-run").get_by_text("Connected to home.", exact=True).wait_for()
                assert page.locator("#pool-found-form").count() == 0
                page.get_by_role("button", name="Add my device", exact=True).click()
                page.wait_for_selector("#pool-join-code")
                assert page.locator("#pool-join-address").inner_text() == f"127.0.0.1:{a.port}"
                assert "approve" not in page.locator("#first-run").inner_text().lower()
                assert a.names() == {"the desk computer"}
                assert not errors
            finally:
                served.close()

    def test_a_pool_joined_on_the_first_screen_is_shown_at_once(self, node_binary, monkeypatch, tmp_path, open_page):
        from poolhouse import api

        with computers(node_binary, monkeypatch, "127.0.0.1", "127.0.0.1") as (a, b):
            a.use()
            api.pool.found("home")
            made = api.pool.add_device(role="owner")
            b.use()
            served = gated(Serving(tmp_path))  # as the app: a founded pool asks for the session the window holds
            try:
                page, errors = open_page(served)
                page.fill("#setup-device-name", "the travel laptop")
                page.get_by_text("Join another pool", exact=True).click()
                page.fill("#pool-join-host", made["addresses"][0])
                page.fill("#pool-join-code-in", made["code"])
                page.get_by_role("button", name="Join that pool", exact=True).click()
                page.locator("#first-run").get_by_text("Connected to home.", exact=True).wait_for()
                assert "starts its own private pool" not in page.locator("#first-run").inner_text()
                assert "the travel laptop" in a.names()
                assert not errors
            finally:
                served.close()

    @pytest.mark.parametrize("accelerator", [False, True])
    def test_setup_uses_actual_capabilities_without_a_train_prepare_choice(self, daemon, open_page, accelerator):
        report = daemon.ui.report
        daemon.ui.report = lambda: {**report(), "accelerator": accelerator}
        page, errors = open_page(daemon)
        page.route("**/ui/models/startup", lambda route: route.fulfill(json={"ok":True, "models":[
            {"model_id":"fixture-decoder", "file":"fixture.gguf", "name":"Fixture decoder", "gb":1,
             "installed":True, "recommended":True}], "memory":{}}))
        page.get_by_role("button", name="Continue", exact=True).click()
        page.locator("#startup-model-choice").wait_for()
        assert page.locator('#first-run input[name="labels"]').count() == 0
        assert "Train models" not in page.locator("#first-run").inner_text()
        assert "Prepare data" not in page.locator("#first-run").inner_text()
        page.get_by_text("Coding folder and availability", exact=True).click()
        page.check("#setup-work-hours")
        page.route("**/ui/setup/prefs", lambda route: route.fulfill(json={"error":"Fixture stops before preparation"}))
        with page.expect_request(lambda request: request.method == "POST" and request.url.endswith("/ui/setup/prefs")) as sent:
            page.get_by_role("button", name="Prepare and continue", exact=True).click()
        body = sent.value.post_data_json
        assert "labels" not in body and "autostart" not in body
        assert body["work_hours"] is True
        assert daemon.ui.settings.on_paused == "stop" and daemon.ui.settings.autostart == "manual"
        assert not errors

    def test_deferred_setup_preserves_an_existing_runtime_install(self, daemon, open_page, monkeypatch):
        import threading

        from poolhouse.fleet import llama
        from poolhouse.fleet.setup_queue import jobs, server
        entered, release = threading.Event(), threading.Event()
        def install(root, **options):
            options["on_progress"]("Downloading model server")
            entered.set()
            assert release.wait(20)
            return root / "managed-server"
        monkeypatch.setattr(llama, "ensure_server", install)
        job = jobs(daemon.ui).start("server", {}, lambda progress: server(daemon.ui, progress))
        page, errors = open_page(daemon)
        try:
            assert entered.wait(5)
            page.get_by_role("button", name="Continue", exact=True).click()
            page.get_by_role("heading", name="Make this device ready", exact=True).wait_for()
            page.get_by_role("button", name="Set up models later", exact=True).click()
            page.wait_for_url("**/#chat")
            assert daemon.ui.settings.setup_done is True
            assert next(row for row in jobs(daemon.ui).all() if row["id"] == job["id"])["state"] == "installing"
            assert not errors
        finally:
            worker = jobs(daemon.ui)._worker
            release.set()
            if worker:
                worker.join(5)
                assert not worker.is_alive()


# -- signing in --------------------------------------------------------------------------
class TestSigningIn:
    @pytest.mark.slow
    def test_a_founded_pool_sends_this_computers_own_window_to_reconnect(self, governed, daemon, open_page):  # noqa: F811
        gated(daemon)
        with hand_typed():
            page, errors = open_page(daemon)
        page.wait_for_selector("#launch-needed:not([hidden])")
        assert "Open the Poolhouse app" in page.locator("#launch-needed .sub").inner_text()
        assert page.locator("input[type=password]").count() == 0
        assert not errors


# -- the pool -------------------------------------------------------------------------
class TestThePoolView:
    def test_a_machine_on_its_own_says_how_to_add_another(self, joined, open_page):
        page, errors = open_page(joined, cookie=joined.cookie)
        page.wait_for_selector("#pool-cards .empty")
        assert "Your pool starts here" in page.locator("#pool-cards").inner_text()
        assert "DEVICES" in page.locator("#pool-stat").inner_text().upper()
        assert not errors

    def test_a_machines_card_says_what_it_is_and_what_it_is_doing(self, with_members,
                                                                  open_page):
        page, errors = open_page(with_members, cookie=with_members.cookie)
        page.wait_for_selector("#pool-cards .member")
        member = page.locator("#pool-cards .member").first
        # the meters draw inside their shadow roots, which inner_text does not enter
        card = member.inner_text() + " " + member.evaluate(
            "n => [...n.querySelectorAll('poolhouse-meter')].map(m => m.shadowRoot.textContent).join(' ')")
        assert "greenhollow" in card
        assert "NVIDIA · CUDA" in card and "Marrowgate 5000" in card
        assert "3 running of 4" in card and "2 waiting" in card
        assert "20.0 GB of 64.0 GB in use" in card
        assert "41% busy" in card and "88% busy" in card
        assert "6.0 GB free of 24.0 GB" in card
        assert "79°C" in card and "2400 MHz" in card and "310.5 W" in card
        assert "throttled" in card
        assert "speech: asr, vad" in card
        assert "3/4" in page.locator("#pool-stat").inner_text()
        assert not errors

    def test_with_no_node_answering_the_connections_say_so_and_offer_the_pool_actions(self, joined, open_page):
        page, errors = open_page(joined, cookie=joined.cookie)
        page.wait_for_selector("#pool-joined .err")
        assert "No node answers" in page.locator("#pool-joined").inner_text()
        assert page.locator("#pool-joined #pool-add-form").count() == 1
        assert page.locator("#pool-joined #pool-join-form").count() == 1
        assert not errors

    @pytest.mark.slow
    def test_the_pool_it_is_in_is_listed_with_a_way_out(self, governed, daemon, open_page):  # noqa: F811
        gated(daemon)
        daemon.cookie = sign_in(daemon)
        daemon.ui.setup_finished()
        page, errors = open_page(daemon, cookie=daemon.cookie)
        connections(page)
        assert daemon.ui.group() in page.locator("#pool-joined").inner_text()
        assert page.locator("#pool-joined button:has-text('Leave')").count() == 1
        assert page.locator("#pool-found-form").count() == 0, "a founded pool is not founded again"
        assert not errors

    def test_sharing_boards_names_the_other_computer_by_its_fingerprint_words(self, node_binary, monkeypatch, tmp_path, open_page):
        from poolhouse import api

        with computers(node_binary, monkeypatch, "127.0.0.1", "127.0.0.1") as (a, b):
            a.use()
            api.pool.found("home", "open")
            made = api.pool.add_device(role="owner")
            b.use()
            api.pool.join(made["addresses"][0], fingerprint=made["fingerprint"])
            theirs = api.pool.status().words  # what the screen of the computer that joined shows
            a.use()
            served = gated(Serving(tmp_path))
            try:
                served.cookie = sign_in(served)
                served.ui.setup_finished()
                page, errors = open_page(served, cookie=served.cookie)
                connections(page)
                row = page.locator("#pool-joined .row", has=page.get_by_role("button", name="Share boards", exact=True))
                assert theirs in row.inner_text(), "the name is the other computer's choice; the words are compared with its screen"
                assert not errors
            finally:
                served.close()

    def test_only_the_founder_s_computer_is_offered_the_setup_for_away_from_home(self, node_binary, monkeypatch, tmp_path, open_page):
        from poolhouse import api

        with computers(node_binary, monkeypatch, "127.0.0.1", "127.0.0.1") as (a, b):
            a.use()
            api.pool.found("home", "open")
            made = api.pool.add_device(role="owner")
            b.use()
            api.pool.join(made["addresses"][0], fingerprint=made["fingerprint"])
            for computer, offered in ((a, 1), (b, 0)):
                computer.use()
                served = gated(Serving(tmp_path / str(offered)))
                try:
                    served.cookie = sign_in(served)
                    served.ui.setup_finished()
                    page, errors = open_page(served, cookie=served.cookie)
                    connections(page)
                    page.get_by_role("button", name="Add my device", exact=True).wait_for()
                    assert page.get_by_role("button", name="Reach devices away from home", exact=True).count() == offered
                    assert not errors
                finally:
                    served.close()

    def test_a_code_on_show_stays_while_the_screen_draws_the_pool_again(self, node_binary, monkeypatch, tmp_path, open_page):
        from poolhouse import api

        with computers(node_binary, monkeypatch, "127.0.0.1") as (a,):
            a.use()
            api.pool.found("home")
            served = gated(Serving(tmp_path))
            try:
                served.cookie = sign_in(served)
                served.ui.setup_finished()
                page, errors = open_page(served, cookie=served.cookie)
                connections(page)
                page.get_by_role("button", name="Join another pool", exact=True).click()
                page.fill("#pool-join-host", "192.0.2.7")
                page.get_by_role("button", name="Add my device", exact=True).click()
                page.wait_for_selector("#pool-join-code")
                shown = page.locator("#pool-join-code").inner_text()
                for _ in range(2):  # the screen reads the pool every few seconds, and the open window changes what it reads
                    with page.expect_response(lambda r: r.url.endswith("/ui/pool"), timeout=15_000):
                        pass
                page.wait_for_timeout(500)
                assert page.locator("#pool-join-code").inner_text() == shown
                assert page.locator("#pool-join-address").inner_text() == f"127.0.0.1:{a.port}"
                assert page.locator("#pool-join-host").input_value() == "192.0.2.7"
                assert not errors
            finally:
                served.close()

    def test_benchmark_options_are_explicit_and_no_command_is_shown(self, joined, open_page):
        page, errors = open_page(joined, cookie=joined.cookie)
        page.locator("#pool-sweep > summary").click()
        page.locator("#pool-sweep").get_by_label("Questions", exact=True).select_option("limit")
        page.locator("#pool-sweep").get_by_label("Question limit", exact=True).fill("40")
        page.locator("#pool-sweep").get_by_label("Run name", exact=False).fill("nightly")
        assert page.locator("#sample").input_value() == "40"
        assert "poolhouse-bench" not in page.locator("#pool-sweep").inner_text()
        assert not errors


# -- chat --------------------------------------------------------------------------------
class TestTheChatView:
    @pytest.fixture(autouse=True)
    def agent_runtime_loaded(self):
        """The first read of the serving models in a process loads the agent runtime, which takes seconds: it is
        loaded before a page waits on that read, so no test's outcome depends on which test ran first."""
        from poolhouse import agent_dependency

        agent_dependency.problem()

    def test_with_nothing_serving_it_says_where_to_start_one(self, joined, open_page):
        page, errors = open_page(joined, cookie=joined.cookie)
        sent = []
        page.on("request", lambda r: sent.append(r.url) if r.method == "POST" and r.url.endswith("/ui/chat") else None)
        page.wait_for_selector("#pool:not([hidden])")
        page.click(RAIL["Chat"])
        # the composer appears once the screen has read which models are serving; every check below is of that drawn screen
        pw.expect(page.locator("#chat-askrow")).to_be_visible()
        page.locator("#conversation-choose-model").click()
        picker = page.get_by_role("dialog", name="Choose a model or workspace agent")
        pw.expect(picker.get_by_text("No chat models are available yet.", exact=True)).to_be_visible()
        pw.expect(picker.get_by_role("button", name="Add New Model (Model Library)")).to_be_visible()
        picker.get_by_role("button", name="Close", exact=True).click()
        page.locator("#ask").fill("hello")
        pw.expect(page.locator("#chat-send")).to_be_disabled()
        page.locator("#ask").press("Enter")
        page.wait_for_timeout(200)
        assert page.locator("#ask").input_value().strip() == "hello" and not sent
        assert not errors

    def test_a_kept_conversation_is_listed_and_opens(self, governed, joined, open_page):  # noqa: F811
        joined.call("/ui/conversations", method="POST", cookie=joined.cookie,
                    headers={"Origin": f"http://127.0.0.1:{joined.port}", "Sec-Fetch-Site": "same-origin"},
                    body={"operation_id": "a" * 32, "model": "thornfield-8B", "title": "about the roof"})
        page, errors = open_page(joined, cookie=joined.cookie)
        page.click(RAIL["Chat"])
        page.wait_for_selector("#chat-list .chatrow")
        assert "about the roof" in page.locator("#chat-list").inner_text()
        page.click("#chat-list .chatrow a")
        page.wait_for_selector("#chat-list .chatrow.on")
        assert not errors

    def test_deleting_one_takes_it_off_the_list(self, governed, joined, open_page):  # noqa: F811
        joined.call("/ui/conversations", method="POST", cookie=joined.cookie,
                    headers={"Origin": f"http://127.0.0.1:{joined.port}", "Sec-Fetch-Site": "same-origin"},
                    body={"operation_id": "a" * 32, "model": "thornfield-8B", "title": "about the roof"})
        page, errors = open_page(joined, cookie=joined.cookie)
        page.click(RAIL["Chat"])
        page.wait_for_selector("#chat-list .chatrow")
        page.get_by_label("Options for about the roof").click()
        page.click("#chat-list .chatrow button:has-text('Delete')")
        page.get_by_role("button", name="Delete conversation", exact=True).click()
        page.wait_for_selector("#chat-list .chatrow", state="detached")
        assert not errors


# -- models ------------------------------------------------------------------------------
class TestTheModelsView:
    def test_a_model_on_this_machine_is_listed_with_its_size(self, joined, open_page):
        (joined.files / "thornfield-8B-Q4_K_M.gguf").write_bytes(b"x" * (2 << 20))
        page, errors = open_page(joined, cookie=joined.cookie)
        open_models(page)
        installed = page.locator("models-view")
        pw.expect(installed).to_contain_text("thornfield-8B (Q4_K_M)")
        pw.expect(installed).to_contain_text("2 MB")
        assert "GiB" in installed.inner_text() and "Free storage on this device" in installed.inner_text()
        assert not errors

    def test_with_no_hub_the_search_box_still_takes_a_query(self, joined, open_page):
        page, errors = open_page(joined, cookie=joined.cookie)
        open_models(page)
        page.get_by_role("button", name="+ Add a model", exact=True).click()
        page.get_by_role("button", name="Hugging Face", exact=True).click()
        page.wait_for_selector("#browser-source")
        page.fill("#hunt", "thornfield")
        page.wait_for_function("() => document.querySelector('model-browser').search.typed === 'thornfield'")
        assert page.locator("#hunt").input_value() == "thornfield"
        assert not errors


# -- settings ----------------------------------------------------------------------------
class TestTheSettingsView:
    def test_it_says_what_this_machine_is_called(self, joined, open_page):
        page, errors = open_page(joined, cookie=joined.cookie)
        page.click(RAIL["Settings"])
        page.wait_for_selector("#settings-sub:not(:empty)")
        assert "studio" in page.locator("#settings-sub").inner_text()
        assert not errors

    def test_saving_download_preferences_preserves_explicit_device_tags(self, joined, open_page):
        page, errors = open_page(joined, cookie=joined.cookie)
        page.click(RAIL["Settings"])
        page.get_by_role("tab", name="Models & providers").click()
        page.check("#download_sources-both")
        page.click("#settings-save")
        page.wait_for_selector("#settings-note .ok")
        assert page.locator("#settings-note .ok").inner_text() == "Preferences saved."
        _, got, _ = joined.call("/ui/settings", cookie=joined.cookie)
        assert got["settings"]["labels"] == []
        assert not errors

    def test_no_screen_shows_the_word_null(self, joined, open_page):
        """`replaceChildren` writes the word "null" for a gap the way `el` never does."""
        page, errors = open_page(joined, cookie=joined.cookie)
        page.wait_for_selector("#pool-cards")
        for tab, ready in (("Chat", "#chat-none, #chat-askrow"),
                           ("Models", "models-view h1"),
                           ("Settings", "#settings-save"),
                           ("Pool", "#pool-cards")):
            if tab == "Models":
                open_models(page)
            elif tab == "Pool":
                reach(page, "pool")  # the Pool button returns to the page last open in Pool, here Models
            else:
                page.click(RAIL[tab])
            page.wait_for_selector(ready)
            shown = page.locator("#root").inner_text()
            assert "\nnull" not in shown and not shown.startswith("null"), tab
        assert not errors

    def test_the_remove_section_lists_what_would_go(self, joined, open_page):
        page, errors = open_page(joined, cookie=joined.cookie)
        page.click(RAIL["Settings"])
        page.get_by_role("tab", name="Maintenance", exact=True).click()
        page.wait_for_selector("#settings-removal label.opt")
        assert "cannot be undone" not in page.locator("#settings-removal").inner_text()
        page.click("#settings-removal button.danger")
        page.wait_for_selector("#settings-removal .hint:has-text('cannot be undone')")
        assert "click again" in page.locator("#settings-removal button.danger").inner_text()
        assert not errors


# -- what fits ---------------------------------------------------------------------------
class TestTheFitView:
    @pytest.fixture(autouse=True)
    def _measured(self, fit_files):
        return fit_files(sample_fits(), room=ROOM).shipped

    def test_the_table_says_what_the_command_says(self, joined, open_page):
        """Every number on the screen is `serve.fit`'s own, so the two cannot disagree."""
        from poolhouse.serve.fit import Fit

        page, errors = open_page(joined, cookie=joined.cookie)
        open_capacity(page)
        page.wait_for_selector("table.fit tbody tr")
        rows = page.locator("table.fit tbody tr")
        assert rows.count() == 2

        _, got, _ = joined.call("/ui/fit.json?users=8", cookie=joined.cookie)
        for i, row in enumerate(got["records"]):
            here = Fit.from_dict(row).at_room(got["at_room"])
            cells = rows.nth(i).locator("td")
            assert cells.nth(1).inner_text() == f"{here.loaded() / GIB:.2f}"
            assert cells.nth(3).inner_text().replace(",", "") == str(here.users(32768))
            assert cells.nth(4).inner_text().replace(",", "") == str(here.longest(8))
        assert not errors

    def test_moving_the_room_asks_again_and_slots_fewer(self, joined, open_page):
        page, errors = open_page(joined, cookie=joined.cookie)
        open_capacity(page)
        page.wait_for_selector("table.fit tbody tr")
        before = page.locator("table.fit tbody tr").first.locator("td").nth(3).inner_text()
        page.select_option("#fit-controls select", "8")
        page.wait_for_function(
            "([was]) => document.querySelector('table.fit tbody td:nth-child(4)')"
            ".textContent !== was", arg=[before])
        after = page.locator("table.fit tbody tr").first.locator("td").nth(3).inner_text()

        _, got, _ = joined.call(f"/ui/fit.json?room={8 * GIB}", cookie=joined.cookie)
        slots = got["records"][0]["slots"][got["ladder"].index(32768)]
        assert after == (f"{slots:,}" if slots else "does not fit")
        assert after != before
        assert "8.0G of room" in page.locator("fit-view").inner_text()
        assert not errors

    def test_both_panels_are_drawn(self, joined, open_page):
        page, errors = open_page(joined, cookie=joined.cookie)
        open_capacity(page)
        page.wait_for_selector(".panels svg path.ln")
        assert page.locator(".panels .panel").count() == 2
        assert page.locator(".panels svg path.ln").count() >= 2
        assert not errors

    def test_the_cursor_over_a_panel_names_every_model_and_lights_the_nearest(
            self, joined, open_page):
        """`fit-charts` reads the panel under the cursor: the tip says what every model
        costs at that point, the line nearest the pointer goes hot, and its row in the table
        lights with it. Fails when the cursor tracking is dropped from either panel."""
        page, errors = open_page(joined, cookie=joined.cookie)
        open_capacity(page)
        page.wait_for_selector(".panels svg path.ln")
        cost = page.locator(".panels .panel").nth(1)
        cost.scroll_into_view_if_needed()
        line = cost.locator("svg path.ln").first.bounding_box()
        page.mouse.move(line["x"] + line["width"] / 2, line["y"] + line["height"] / 2)

        tip = cost.locator(".tip")
        pw.expect(tip).to_be_visible()
        pw.expect(tip).to_contain_text("users at")
        rows = page.locator("table.fit tbody tr").count()
        assert tip.locator("div").count() == rows + 1, "a head and a line for every model"
        pw.expect(cost.locator("svg path.ln.hot")).to_have_count(1)
        pw.expect(page.locator("table.fit tbody tr.hot")).to_have_count(1)
        assert not errors

    def test_dragging_across_the_cost_panel_narrows_the_users_axis(self, joined, open_page):
        """A drag across the panel is a zoom into that span, and a double-click puts the
        whole axis back. Fails when the drag no longer narrows it, and when the
        double-click no longer restores it."""
        page, errors = open_page(joined, cookie=joined.cookie)
        open_capacity(page)
        page.wait_for_selector(".panels svg path.ln")
        cost = page.locator(".panels .panel").nth(1).locator("svg")
        cost.scroll_into_view_if_needed()

        def ticks():
            return cost.locator("text").all_text_contents()

        whole = ticks()

        box = cost.bounding_box()
        page.mouse.move(box["x"] + box["width"] * 0.4, box["y"] + box["height"] * 0.5)
        page.mouse.down()
        page.mouse.move(box["x"] + box["width"] * 0.7, box["y"] + box["height"] * 0.5,
                        steps=6)
        page.mouse.up()
        page.wait_for_function("([was]) => [...document.querySelectorAll("
                               "'.panels .panel:nth-of-type(2) svg text')]"
                               ".map(t => t.textContent).join() !== was",
                               arg=[",".join(whole)])
        assert ticks() != whole

        page.mouse.dblclick(box["x"] + box["width"] / 2, box["y"] + box["height"] * 0.5)
        page.wait_for_function("([was]) => [...document.querySelectorAll("
                               "'.panels .panel:nth-of-type(2) svg text')]"
                               ".map(t => t.textContent).join() === was",
                               arg=[",".join(whole)])
        assert not errors

    def test_the_other_two_views_open(self, joined, open_page):
        page, errors = open_page(joined, cookie=joined.cookie)
        open_capacity(page)
        page.wait_for_selector("#fit-views button")
        page.click("#fit-views button:has-text('Quality & speed')")
        page.wait_for_selector("#fit-heading:has-text('Quality & speed')")
        page.click("#fit-views button:has-text('Usage history')")
        page.wait_for_selector("#fit-heading:has-text('Usage history')")
        assert "answers no questions" in page.locator("#fit-body").inner_text()
        assert not errors

    def test_the_fit_page_on_its_own_carries_no_other_screen(self, open_page):
        """`poolhouse serve fit --ui` puts up the same component with no daemon behind it."""
        import threading

        from poolhouse.fleet.ui import serve_page

        httpd = serve_page(name="atrium")
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            served = type("Served", (), {"port": httpd.server_port})()
            page, errors = open_page(served, path="/ui/fit")
            page.wait_for_selector("table.fit tbody tr")
            assert page.locator("fleet-nav").count() == 0
            assert page.locator("pool-view").count() == 0
            assert not errors
        finally:
            httpd.shutdown()
            httpd.server_close()


class TestClosingTheWindow:
    """The question the native window asks, drawn by the page behind it."""

    def test_a_machine_on_its_own_is_not_told_it_belongs_to_a_pool(self, daemon,
                                                                     open_page):
        daemon.call("/ui/setup/done", method="POST")
        page, errors = open_page(daemon)
        page.wait_for_function("() => typeof window.poolhouseAskOnClose === 'function'")

        page.evaluate("window.poolhouseAskOnClose()")
        page.wait_for_selector("#close-sheet[open] #close-why")

        assert "part of your pool" not in page.locator("#close-why").inner_text()
        assert "Stays reachable" in page.locator("#close-background-d").inner_text()
        assert not errors

    @pytest.mark.slow
    def test_a_machine_in_a_pool_is_told_what_the_others_lose(self, governed, daemon, open_page):  # noqa: F811
        gated(daemon)
        daemon.cookie = sign_in(daemon)
        daemon.ui.setup_finished()
        page, errors = open_page(daemon, cookie=daemon.cookie)
        page.wait_for_function("() => typeof window.poolhouseAskOnClose === 'function'")

        page.evaluate("window.poolhouseAskOnClose()")
        page.wait_for_selector("#close-sheet[open] #close-why")

        assert "part of your pool" in page.locator("#close-why").inner_text()
        assert "Leaves the pool" in page.locator("#close-quit-d").inner_text()
        assert not errors


def old_build_pool(state: Path) -> None:
    """The saved admits of the node in ``state`` made as the build before roles wrote them: naming no person."""
    [pool] = (state / "pools").iterdir()
    held = json.loads((pool / "acts.json").read_text(encoding="utf-8"))
    admits = [act for act in held["acts"] if act["kind"] == "admit"]
    assert admits, held
    for act in admits:
        del act["body"]["person"]
    (pool / "acts.json").write_text(json.dumps(held), encoding="utf-8")


def test_the_page_says_a_pool_was_set_aside_and_the_device_is_in_none(node_binary, monkeypatch, tmp_path, open_page):
    from poolhouse import api, node_launch
    from poolhouse.fleet import service_pool

    with computers(node_binary, monkeypatch, "127.0.0.1", "127.0.0.1") as (a, b):
        a.use()
        api.pool.found("home")
        made = api.pool.add_device(role="owner")
        b.use()
        api.pool.join(made["addresses"][0], made["code"])
        a.use()
        assert service_pool.Pool(a.state).joined()

        node_launch.stop_node(a.state)
        old_build_pool(a.state)
        node_launch.ensure_node(a.state, extra=["--listen", "127.0.0.1:0", "--allow-loopback"])

        status = api.pool.status()
        assert status.governance == "unfounded" and [m.this_device for m in status.members] == [True]
        assert "set aside" in status.set_aside and "add your devices again" in status.set_aside
        assert "phone's approval lapse" in status.set_aside
        assert not service_pool.Pool(a.state).joined(), "so no member listener is opened"
        assert len(list((a.state / "pools-set-aside").iterdir())) == 1 and not list((a.state / "pools").iterdir())

        served = gated(Serving(tmp_path))
        try:
            served.cookie = sign_in(served)
            served.ui.setup_finished()
            page, errors = open_page(served, cookie=served.cookie)
            connections(page)
            page.locator("#pool-set-aside").wait_for()
            assert page.locator("#pool-set-aside").inner_text() == status.set_aside
            assert not errors
        finally:
            served.close()
