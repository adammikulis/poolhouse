"""Pool overview and benchmark controls driven in Chromium, on a daemon simulated in the browser (tests/web_assets.py)."""

import runpy
from pathlib import Path

import pytest
from web_assets import SimulatedDaemon, canned, fleet_answer, pool_answer

pytestmark = pytest.mark.slow


@pytest.fixture
def pool_page(browser_owner):
    """``open(answers)`` shows the Pool page of a simulated daemon: ``(page, errors)``."""
    pytest.importorskip("playwright.sync_api")
    errors = []
    with browser_owner.pages(viewport={"width": 1280, "height": 900}) as page:
        page.on("pageerror", lambda error: errors.append(str(error)))

        def show(answers):
            daemon = SimulatedDaemon(answers)
            daemon.attach(page)
            page.goto(daemon.url + "#pool")
            return page, errors

        yield show


def test_pool_capacity_selection_and_leave_failure(pool_page):
    from playwright.sync_api import expect
    fleet = fleet_answer({"name": "cedar", "slots": 3, "device": {}, "models": ["demo-model"]})
    left = []

    def pool(request):
        if request.request.method == "DELETE":
            left.append(request.request.url)
            return canned(request, {"error": "Pool has active jobs"}, 400)
        return canned(request, pool_answer("governed"))

    page, errors = pool_page({"/ui/fleet": lambda request: canned(request, fleet), "/ui/pool": pool})
    expect(page.locator("#pool-stat")).to_contain_text("0/3")
    expect(page.get_by_role("heading", name="Devices", exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="Your pools", exact=True)).to_be_visible()
    page.locator("#pool-joined").get_by_role("button", name="Leave", exact=True).click()
    expect(page.locator("#pool-joined [role=alert]")).to_have_text("Pool has active jobs")
    assert len(left) == 1
    page.locator("#pool-sweep summary").first.click()
    page.locator("#bench-model-0").check()
    expect(page.locator("#benchmark-run")).to_be_enabled()
    fleet["members"].clear()
    page.evaluate("document.querySelector('pool-view').draw()")
    expect(page.locator("#benchmark-run")).to_be_disabled()
    expect(page.locator("#benchmark-status")).to_contain_text("Choose at least one device")
    assert not errors


def test_benchmark_rejection_and_stop_error_are_visible(pool_page):
    from playwright.sync_api import expect
    page, errors = pool_page({"/ui/fleet": fleet_answer({"name": "cedar", "device": {}, "models": ["demo-model"]}),
                              "/ui/bench/sweep": {"ok": False}})
    page.locator("#pool-sweep summary").first.click()
    page.locator("#bench-model-0").check()
    page.locator("#benchmark-run").click()
    expect(page.locator("#benchmark-status")).to_contain_text("Could not start benchmark")
    expect(page.locator("#benchmark-stop")).to_be_hidden()
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors


def test_pool_fingerprint_can_be_copied_without_using_device_name(pool_page):
    from playwright.sync_api import expect

    answer = pool_answer('governed')
    member = answer['pool']['members'][0]
    member['name'] = 'Display name'
    member['fingerprint'] = 'a' * 64
    page, errors = pool_page({'/ui/pool': answer})
    page.context.grant_permissions(['clipboard-read', 'clipboard-write'])
    expect(page.get_by_role('heading', name='Your pools', exact=True)).to_be_visible()
    page.get_by_text('Fingerprint', exact=True).click()
    expect(page.locator('.device-fingerprint code')).to_have_text('a' * 64)
    page.get_by_role('button', name='Copy fingerprint').click()
    expect(page.locator('.device-fingerprint [role=status]')).to_have_text('Copied')
    assert page.evaluate('navigator.clipboard.readText()') == 'a' * 64
    page.evaluate("() => { navigator.clipboard.writeText = () => Promise.reject(new Error('unavailable')); }")
    page.get_by_role('button', name='Copy fingerprint').click()
    expect(page.locator('.device-fingerprint [role=status]')).to_have_text('Select the fingerprint to copy it.')
    expect(page.locator('.device-fingerprint code')).to_have_text('a' * 64)
    assert not errors


def test_the_pool_page_of_a_build_with_no_benchmark_panel_draws_with_no_error(pool_page, monkeypatch):
    from playwright.sync_api import expect

    from poolhouse.fleet import page as fleet_page

    monkeypatch.setattr(fleet_page, "_absent", lambda part: part == "fleet-benchmark")
    page, errors = pool_page({"/ui/fleet": fleet_answer({"name": "cedar", "slots": 3, "device": {}, "models": []})})
    expect(page.locator("#pool-stat")).to_contain_text("0/3")
    expect(page.locator("fleet-benchmark")).to_have_count(0)
    assert not errors


def test_the_release_walk_settles_beside_a_long_poll_and_not_beside_a_question_with_no_answer(pool_page):
    smoke = runpy.run_path(str(Path(__file__).resolve().parents[1] / "packaging/smoke.py"))
    page, _ = pool_page({"/ui/fleet": fleet_answer({"name": "cedar", "device": {}, "models": []})})
    page.route("**/unanswered**", lambda route: None)
    asked = smoke["watch"](page)
    page.evaluate("fetch('/unanswered/wait?after=1&timeout=20'); null")
    smoke["settle"](page, asked)
    page.evaluate("fetch('/unanswered/ui/models'); null")
    with pytest.raises(AssertionError, match=r"never settled.*unanswered/ui/models"):
        smoke["settle"](page, asked, polls=10)


def test_the_release_walk_counts_a_refusal_and_not_a_state_the_page_draws(pool_page):
    smoke = runpy.run_path(str(Path(__file__).resolve().parents[1] / "packaging/smoke.py"))
    page, _ = pool_page({"/ui/fleet": fleet_answer({"name": "cedar", "device": {}, "models": []}),
                         "/ui/unjoined": lambda request: canned(request, {"error": "join", "person_setup_required": True}, 403),
                         "/ui/forbidden": lambda request: canned(request, {"error": "no"}, 403),
                         "/ui/absent": lambda request: canned(request, {"error": "not in this build"}, 501),
                         "/ui/broken": lambda request: canned(request, {"error": "no"}, 400)})
    counted = []
    for path in ("/ui/unjoined", "/ui/forbidden", "/ui/absent", "/ui/broken"):
        with page.expect_response("**" + path) as answered:
            page.evaluate("path => { fetch(path); }", path)
        counted.append(smoke["refused"](answered.value))
    assert counted == [False, True, False, True]
