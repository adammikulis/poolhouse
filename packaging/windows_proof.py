"""Installs the Windows setup this build made and uses it, on a CI machine where Poolhouse has never been.

    python packaging/windows_proof.py dist/bundle

A silent install, the `poolhouse` command, the Tailscale library it carries, the app's own window (driven over its WebView2 debugging port) signed in to the daemon it
started, first run and every screen, a pool founded, an install over the running copy that keeps the pool, and uninstall. It changes
the machine it runs on (programs, the user's state folder), so it runs only where CI is set and neither the state folder nor the
installed app is there yet: it removes no state, whoever made it.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from contextlib import suppress
from pathlib import Path

import psutil
from bundle_check import NOTICES, carries_tailnet
from playwright.sync_api import Browser, Error, Page, sync_playwright
from smoke import every_screen, first_run, watch

if sys.platform == "win32":
    import winreg

PORT = 8770
DEBUG_PORT = 9333
STARTS_S = 300.0
STATE = Path.home() / ".poolhouse"
EARLIER = ".poolhouse-build"   # in the home folder, where the release build keeps the state of its steps before this one


def step(what: str) -> None:
    print(f"\n== {what}", flush=True)


def run(argv: list[str], *, timeout: float = 600.0) -> str:
    done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    if done.returncode:
        raise SystemExit(f"{argv} exited {done.returncode}\n{done.stdout}\n{done.stderr}")
    return done.stdout


def wait(what: str, probe, window: subprocess.Popen):
    """``probe()``'s first answer, asked until ``STARTS_S``; the window ending first is the failure."""
    deadline = time.monotonic() + STARTS_S
    while time.monotonic() < deadline:
        with suppress(OSError, ValueError):
            if found := probe():
                return found
        if window.poll() is not None:
            raise SystemExit(f"the app ended with {window.returncode} before {what}")
        time.sleep(1)
    raise SystemExit(f"no {what} within {STARTS_S:.0f}s")


def running_from(*folders: Path) -> list[psutil.Process]:
    """The programs whose executable is under one of ``folders``."""
    return [process for process in psutil.process_iter(["exe"])
            if process.info["exe"] and any(Path(process.info["exe"]).is_relative_to(folder) for folder in folders)]


def end_what_runs_from(*folders: Path) -> None:
    ours = running_from(*folders)
    for process in ours:
        with suppress(psutil.NoSuchProcess):
            process.kill()
    psutil.wait_procs(ours, timeout=30)


def install_over(setup: Path, folder: Path) -> Path:
    """Run the setup over the running app: the older daemon has ended by the time it is done."""
    older = [process for process in running_from(folder) if process.info["exe"].endswith("poolhouse-headless.exe")]
    if not older:
        raise SystemExit("no daemon ran from the installed folder before installing over it")
    app = install(setup, folder)
    _, alive = psutil.wait_procs(older, timeout=5)
    if alive:
        raise SystemExit(f"installing over left the older daemon running: {[process.pid for process in alive]}")
    return app


def healthy() -> bool:
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=5) as answer:   # fixed loopback http
        return bool(json.loads(answer.read()).get("ok"))


def never_been_here(*folders: Path) -> None:
    """Refuses a machine that has Poolhouse, before anything on it is ended, installed or removed."""
    found = [f"{folder} holding {sorted(one.name for one in folder.iterdir())[:20]}" for folder in folders if folder.exists()]
    if found:
        raise SystemExit(f"Poolhouse is already here, so nothing was done: {'; '.join(found)}")


def install(setup: Path, folder: Path) -> Path:
    """Run the setup silently; the app's own program in the folder it installs to."""
    run([str(setup), "/S"])
    apps = [one for one in folder.glob("*.exe") if one.name not in {"uninstall.exe", "poolhouse-headless.exe"}]
    missing = [name for name in ("poolhouse-headless.exe", "poolhouse.cmd", "uninstall.exe") if not (folder / name).is_file()]
    if len(apps) != 1 or missing:
        raise SystemExit(f"{folder} lacks {missing} or holds not one app: {sorted(p.name for p in folder.glob('*'))}")
    return apps[0]


def debuggable(app: Path) -> dict[str, str]:
    """The environment under which ``app``'s window listens for a debugger. An elevated program, as every one on a runner is, takes its
    webview's extra arguments from the machine's setting and not from its environment or the user's."""
    asked = f"--remote-debugging-port={DEBUG_PORT}"
    with winreg.CreateKey(winreg.HKEY_LOCAL_MACHINE, r"Software\Policies\Microsoft\Edge\WebView2\AdditionalBrowserArguments") as key:
        winreg.SetValueEx(key, app.name, 0, winreg.REG_SZ, asked)
    return {**os.environ, "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": asked}


def opened(app: Path, playwright) -> tuple[subprocess.Popen, Browser, Page]:
    """The installed app, started, with its window's page once it shows the daemon it started."""
    window = subprocess.Popen([str(app)], env=debuggable(app))
    wait("daemon answering", healthy, window)

    def attach():
        try:
            browser = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{DEBUG_PORT}")
        except Error:   # the webview is still starting
            return None
        for page in (p for context in browser.contexts for p in context.pages):
            if page.url.startswith(f"http://127.0.0.1:{PORT}/"):
                return browser, page
        browser.close()
        return None

    browser, page = wait("window showing the daemon's page", attach, window)
    page.set_default_timeout(60_000)
    return window, browser, page


def call(page: Page, method: str, path: str, body: dict | None = None) -> dict:
    """The page's own request, with its own session."""
    answer = page.evaluate("""async ([method, path, body]) => {
        const r = await fetch(path, {method, headers: {"X-Poolhouse-UI": "1", "Content-Type": "application/json"},
                                     body: body === null ? undefined : JSON.stringify(body)});
        return {status: r.status, body: await r.json()};
    }""", [method, path, body])
    if answer["status"] != 200:
        raise SystemExit(f"{method} {path} answered {answer['status']}: {answer['body']}")
    return answer["body"]


def close(window: subprocess.Popen, browser: Browser) -> None:
    with suppress(Exception):
        browser.close()
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(window.pid)], capture_output=True, check=False)


def logs() -> None:
    for process in psutil.process_iter(["name", "cmdline"]):   # what the window's webview was started with
        if process.info["name"] == "msedgewebview2.exe" and "--type=" not in " ".join(process.info["cmdline"] or []):
            print("webview:", " ".join(process.info["cmdline"] or []), flush=True)
    for found in (path for name in ("traind.log", "node.log", "supervisor.log") for path in STATE.rglob(name)):
        print(f"\n---- {found}\n{found.read_text(encoding='utf-8', errors='replace')[-6000:]}", flush=True)


def uninstall(folder: Path) -> None:
    """Uninstalling takes the app and its command away and leaves the user's state."""
    step("uninstall")
    run([str(folder / "uninstall.exe"), "/S"])
    installed = [folder / name for name in ("poolhouse-headless.exe", "poolhouse.cmd")]
    deadline = time.monotonic() + 120
    while any(one.exists() for one in installed) and time.monotonic() < deadline:
        time.sleep(1)
    left = [one.name for one in installed if one.exists()]
    if left or not STATE.is_dir():
        running = [(process.pid, process.info["exe"]) for process in running_from(folder)]
        raise SystemExit(f"uninstalling left {left}, running {running}; the user's state is there: {STATE.is_dir()}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("bundle", type=Path)
    args = ap.parse_args()
    if sys.platform != "win32" or os.environ.get("CI") != "true":
        raise SystemExit("this installs programs: it runs only on a CI Windows machine")
    for name in ("PYTHONPATH", "POOLHOUSE_HOME"):   # this script's imports are done: the installed app gets a person's environment
        os.environ.pop(name, None)
    setup, = args.bundle.resolve().glob("*-setup.exe")
    folder = Path(os.environ["LOCALAPPDATA"]) / "Poolhouse"
    shots = args.bundle.resolve().parent
    never_been_here(STATE, folder)
    try:
        step("what the earlier steps started from the bundle and their own state is ended")
        end_what_runs_from(args.bundle.resolve(), Path.home() / EARLIER)
        step(f"silent install of {setup.name}")
        app = install(setup, folder)
        step("the installed poolhouse command")
        said = run(["cmd", "/c", str(folder / "poolhouse.cmd"), "--version"])
        if not said.startswith("Poolhouse "):
            raise SystemExit(f"poolhouse --version said {said!r}")
        print(said.strip())
        step("the installed app carries the Tailscale library, which loads, and its licence notices")
        carries_tailnet(folder / "poolhouse-headless.exe", folder / NOTICES)
        with sync_playwright() as playwright:
            step("the app starts its daemon and its window is signed in")
            window, browser, page = opened(app, playwright)
            asked = watch(page)
            first_run(page, "windows-runner")
            every_screen(page, asked)
            page.screenshot(path=str(shots / "windows-app.png"))
            step("founding a pool from the window")
            call(page, "POST", "/ui/pool/found", {"name": "proof pool"})

            step("installing over the running app keeps the pool")
            app = install_over(setup, folder)
            close(window, browser)
            window, browser, page = opened(app, playwright)
            page.wait_for_selector("#app:not([hidden])")
            shown = call(page, "GET", "/ui/pool")
            if "proof pool" not in json.dumps(shown):
                raise SystemExit(f"the pool is gone after installing over: {shown}")
            page.screenshot(path=str(shots / "windows-installed-over.png"))
            close(window, browser)

        uninstall(folder)
        print("\nthe Windows app installed, ran signed in, founded a pool, was installed over and uninstalled")
        return 0
    except BaseException:
        with suppress(OSError):
            logs()
        raise


if __name__ == "__main__":
    raise SystemExit(main())
