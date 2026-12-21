"""Drives a running bundle's page in headless Chromium: first run, every tab."""

from __future__ import annotations

import argparse
import sys

from playwright.sync_api import Error, Page, Response, sync_playwright

from poolhouse.fleet.launch_open import ticket_url

SCREENS = ["chat", "pool", "fit", "models", "settings"]


def launch_url(base: str) -> str:
    """The page URL carrying a one-use sign-in ticket.

    A page opened by hand is refused ("Open from its own window"), so the walk asks as every
    launcher does (`poolhouse.fleet.launch_open.ticket_url`), which refuses an agent.
    """
    return f"{base}/ui/?{ticket_url().partition('?')[2]}"


def press(page: Page, label: str) -> None:
    """Presses the wizard button with exactly this label."""
    page.click(f"#first-run button:text-is('{label}')")


def first_run(page: Page, name: str) -> None:
    """Complete setup through explicit model deferral; smoke never starts compute."""
    page.get_by_role("heading", name="Welcome to Poolhouse", exact=True).wait_for()
    page.fill("#setup-device-name", name)
    press(page, "Continue")
    page.get_by_role("heading", name="Make this device ready", exact=True).wait_for()
    press(page, "Set up models later")
    page.wait_for_selector("#app:not([hidden])")


def watch(page: Page) -> set:
    """The requests ``page`` has asked and not been answered, kept current from now on. A long poll (``.../wait?...``) stays open by design and
    is never one of them."""
    asked: set = set()
    page.on("request", lambda request: None if "/wait?" in request.url else asked.add(request))
    page.on("requestfinished", lambda request: asked.discard(request))
    page.on("requestfailed", lambda request: asked.discard(request))
    return asked


def settle(page: Page, asked: set, polls: int = 200) -> None:
    """Waits until the page has had every answer for half a second."""
    quiet = 0
    for _ in range(polls):
        page.wait_for_timeout(100)
        quiet = 0 if asked else quiet + 1
        if quiet == 5:
            return
    raise AssertionError(f"the page never settled: {sorted(request.url for request in asked)}")


def refused(response: Response) -> bool:
    """Whether an answer is a failure of the page. Two are states it draws: 501, a feature not in this build, and a 403 that says the person
    has not joined the workspace yet, which is where a first run that deferred everything stands."""
    if response.status < 400 or response.status == 501:
        return False
    if response.status != 403:
        return True
    try:
        answer = response.json()
    except (ValueError, Error):
        return True
    return not (isinstance(answer, dict) and answer.get("person_setup_required") is True)


def every_screen(page: Page, asked: set) -> None:
    """Goes to each screen by its route and waits for it to show and for what it asked to be answered."""
    for route in SCREENS:
        page.evaluate("route => { location.hash = route; }", route)
        page.wait_for_selector(f"#{route}:not([hidden])")
        settle(page, asked)


def main() -> int:
    """Returns 0 when every screen drew with no error in the page."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("base", help="the daemon, e.g. http://127.0.0.1:8899")
    ap.add_argument("--screenshot", help="where to save the last screen")
    args = ap.parse_args()
    url = launch_url(args.base)

    errors: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1400, "height": 950})
        page.set_default_timeout(20_000)
        page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        page.on("console", lambda m: errors.append(f"console: {m.text}")
                if m.type == "error" and "Failed to load resource" not in m.text else None)
        page.on("response", lambda r: errors.append(f"{r.status} {r.url}") if refused(r) else None)
        asked = watch(page)
        try:
            page.goto(url)
            first_run(page, "ci-runner")
            every_screen(page, asked)
        finally:
            if args.screenshot:
                page.screenshot(path=args.screenshot, full_page=True)
            browser.close()
    for line in errors:
        print(line, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
