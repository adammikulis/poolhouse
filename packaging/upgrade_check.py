"""Install ml-stack 0.2.1, upgrade it with this tree's installer, and check that the upgraded install works.

For a computer that is thrown away afterwards: it installs, starts and removes real programs, services and state of the account that
runs it, so it refuses to run outside GitHub Actions. The old installer and its downloads are the ones the v0.2.1 release
published, held to their digests. Every installer runs with no input to answer a prompt with.

    python packaging/upgrade_check.py headless --ref COMMIT --repo OWNER/NAME    # install.sh / install.ps1 -Headless
    python packaging/upgrade_check.py app --bundle poolhouse-OS-ARCH-X.zip        # the app, from a built bundle
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RELEASE = "https://github.com/adammikulis/poolhouse/releases/download/v0.2.1/"
DIGESTS = {
    "install.sh": "a7a843f50f2ebad9a225d74c9a1cc32462e6efc238e0e98cfddacf57babce75b",
    "install.ps1": "9a7c7e0cfc4d7f572b05e27ce3ef4422509f3c3ba3c90f2ff9c73fea771b7564",
    "ml-stack-macos-arm64-v0.2.1.zip": "00cae9a0b42afd473a602aa1048d46e6652fd5145f8a9a5f6d560ac2ad804c7e",
    "ml-stack-windows-x86_64-v0.2.1.zip": "84e685367fd87997b633ca5734c7590a18a9d13e33da32ecf5668e9d05aa1126",
}
WINDOWS = sys.platform == "win32"
HOME = Path.home()
LOCAL = Path(os.environ.get("LOCALAPPDATA") or HOME / "AppData" / "Local")
WINDOW: list[subprocess.Popen] = []   # the window this check opened
HEALTH = "http://127.0.0.1:8770/health"
INSTALL_SECONDS = 1800
KEPT = (".ml-stack/traind/files/mine.jsonl", ".ml-stack/bench/mine.txt", ".cache/huggingface/hub/upgrade-check")
"""Files the person made: the upgrade leaves them."""


def say(text: str) -> None:
    print(text, flush=True)


def run(argv: list[str], env: dict[str, str] | None = None, *, seconds: int = INSTALL_SECONDS, check: bool = True) -> str:
    """Run a command with nothing on its input, showing what it says. It writes to a file, not a pipe: a daemon it starts holds what
    it inherited open, and a pipe would be waited on for as long as the daemon lives."""
    say(f"$ {' '.join(argv)}")
    with tempfile.TemporaryFile() as out:
        try:
            done = subprocess.run(argv, env={**os.environ, **(env or {})}, stdin=subprocess.DEVNULL, stdout=out,
                                  stderr=subprocess.STDOUT, timeout=seconds, check=False)
            ended = done.returncode
        except subprocess.TimeoutExpired:
            ended = None
        out.seek(0)
        said = out.read().decode("utf-8", errors="replace")
    say(said)
    if ended is None:
        processes()
        raise SystemExit(f"FAIL: no end after {seconds} s: something waits for an answer or hangs")
    if check and ended:
        raise SystemExit(f"FAIL: exit {ended} from {argv[0]}")
    return said


def fetch(name: str, into: Path) -> Path:
    target = into / name
    with urllib.request.urlopen(RELEASE + name, timeout=600) as answer, target.open("wb") as out:   # noqa: S310 -- a fixed https address
        shutil.copyfileobj(answer, out)
    if hashlib.sha256(target.read_bytes()).hexdigest() != DIGESTS[name]:
        raise SystemExit(f"FAIL: {name} is not the file the v0.2.1 release published")
    return target


def installer(script: Path, mode: str) -> list[str]:
    if WINDOWS:
        flags = [] if mode == "app" else ["-Headless"]
        return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), *flags]
    return ["sh", str(script), *([] if mode == "app" else ["--headless"])]


def health() -> dict | None:
    try:
        with urllib.request.urlopen(HEALTH, timeout=5) as answer:   # noqa: S310 -- a fixed loopback address
            return json.load(answer)
    except (OSError, ValueError):
        return None


def wait_until(ready, *, seconds: int, unless) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not unless():
        if ready():
            return True
        time.sleep(3)
    return bool(ready())


def wait_for(what: str, ready, seconds: int = 300):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        found = ready()
        if found:
            say(f"ok: {what}")
            return found
        time.sleep(3)
    processes()
    logs()
    raise SystemExit(f"FAIL: not within {seconds} s: {what}")


def table() -> list[str]:
    """One line for each process: its id and command line."""
    if WINDOWS:
        ask = "Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId) $($_.CommandLine)\" }"
        argv = ["powershell", "-NoProfile", "-Command", ask]
    else:
        argv = ["ps", "-axww", "-o", "pid=,command="]
    return subprocess.run(argv, capture_output=True, encoding="utf-8", errors="replace", check=False, timeout=120).stdout.splitlines()


def processes() -> None:
    say("\n".join(line for line in table() if "stack" in line or "poolhouse" in line.lower()))


def logs() -> None:
    for log in (HOME / ".ml-stack" / "traind.log", HOME / ".poolhouse" / "traind.log"):
        if log.is_file():
            say(f"--- {log}\n" + log.read_text(encoding="utf-8", errors="replace")[-6000:])


def old_processes() -> list[str]:
    marks = ("ml-stack-headless", "ml-stack-app", "ml_stack.", "ml-stack-traind", "ml-stack.app/", f"ml-stack{os.sep}venv")
    return [line for line in table() if any(mark in line for mark in marks)]


def listener() -> str:
    """The command line of the process that listens on the daemon's port."""
    if WINDOWS:
        ask = ("$p = (Get-NetTCPConnection -LocalPort 8770 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1)."
               "OwningProcess; if ($p) { (Get-CimInstance Win32_Process -Filter \"ProcessId=$p\").CommandLine }")
        argv = ["powershell", "-NoProfile", "-Command", ask]
        return subprocess.run(argv, capture_output=True, encoding="utf-8", errors="replace", check=False, timeout=120).stdout.strip()
    pids = subprocess.run(["lsof", "-nP", "-t", "-iTCP:8770", "-sTCP:LISTEN"], capture_output=True, text=True, check=False).stdout.split()
    return " ".join(subprocess.run(["ps", "-ww", "-o", "command=", "-p", pid], capture_output=True, text=True, check=False).stdout.strip()
                    for pid in pids)


def starts_at_login(name: str) -> bool:
    """Whether the program ``name`` (ml-stack or poolhouse) is set to start at login."""
    if WINDOWS:
        task = subprocess.run(["schtasks", "/Query", "/TN", f"com.{name}.traind.login"], capture_output=True, check=False)
        startup = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup" / f"{name}-traind.cmd"
        return task.returncode == 0 or startup.is_file()
    return (HOME / "Library" / "LaunchAgents" / f"com.{name}.traind.plist").is_file()


def old_traces() -> list[str]:
    """What of an ml-stack install is on the computer."""
    paths = [HOME / ".ml-stack" / part for part in ("venv", "traind/token", "traind/settings.json", "cluster.key", "llama.cpp")]
    if WINDOWS:
        paths += [LOCAL / "ml-stack" / "venv", LOCAL / "ml-stack" / "ml-stack-app.exe", LOCAL / "Programs" / "ml-stack"]
    else:
        paths += [Path("/Applications/ml-stack.app"), HOME / "Applications" / "ml-stack.app"]
        paths += sorted((HOME / ".local" / "bin").glob("ml-stack*"))
    found = [str(p) for p in paths if p.exists() or p.is_symlink()]
    return found + (["its start at login"] if starts_at_login("ml-stack") else [])


def window_program(folder: Path) -> Path:
    """The program a Windows installer put in ``folder`` for the person to open."""
    found = sorted(path for path in folder.glob("*.exe") if path.stem.lower() != "uninstall")
    if not found:
        raise SystemExit(f"FAIL: no program to open in {folder}: {[p.name for p in folder.glob('*')]}")
    return found[0]


def install_old(mode: str, work: Path) -> None:
    say(f"\n== ml-stack 0.2.1, {mode}")
    script = fetch("install.ps1" if WINDOWS else "install.sh", work)
    env = {"ML_STACK_MODE": mode, "ML_STACK_MODELS": "none", "ML_STACK_NAME": "upgrade-check"}
    if mode == "headless":   # with a passphrase the installer makes its pool, starts the daemon and sets it to start at login
        env.update({"ML_STACK_REF": "v0.2.1", "ML_STACK_PASSPHRASE": "words of an upgrade check, of no account"})
    else:
        env["ML_STACK_OFFLINE_ZIP"] = str(fetch(f"ml-stack-{'windows-x86_64' if WINDOWS else 'macos-arm64'}-v0.2.1.zip", work))
    run(installer(script, mode), env)
    if mode == "app":   # the person opens it and chooses, in its settings, that it starts when they log in
        if WINDOWS:
            program = LOCAL / "Programs" / "ml-stack" / "ml-stack-headless.exe"
            subprocess.Popen([str(window_program(LOCAL / "ml-stack"))], stdin=subprocess.DEVNULL)
        else:
            program = Path("/Applications/ml-stack.app/Contents/MacOS/ml-stack-headless")
        wait_for("the 0.2.1 app serves", health)
        # on another port, or the launcher says it is already running and passes nothing on to the daemon
        run([str(program), "--port", "8772", "--persist"], seconds=300)
    wait_for("the 0.2.1 daemon answers", health)
    if not starts_at_login("ml-stack"):
        raise SystemExit("FAIL: the 0.2.1 install is not set to start at login, so this does not check what an install leaves")
    say(f"0.2.1 is installed and listening: {listener()}")
    for part in KEPT:
        (HOME / part).parent.mkdir(parents=True, exist_ok=True)
        (HOME / part).write_text("mine", encoding="utf-8")


def new_python(mode: str) -> Path:
    root = LOCAL / "poolhouse" / "venv" / "Scripts" if WINDOWS else HOME / ".poolhouse" / "venv" / "bin"
    return root / ("python.exe" if WINDOWS else "python")


def upgrade(args: argparse.Namespace) -> None:
    say(f"\n== upgrade to this tree, {args.mode}")
    script = ROOT / "packaging" / ("install.ps1" if WINDOWS else "install.sh")
    env = {"POOLHOUSE_MODE": args.mode, "POOLHOUSE_MODELS": "none", "POOLHOUSE_NAME": "upgrade-check"}
    if args.mode == "headless":
        env.update(POOLHOUSE_REF=args.ref, POOLHOUSE_REPO=args.repo)
    else:
        env["POOLHOUSE_OFFLINE_ZIP"] = str(Path(args.bundle).resolve())
    said = run(installer(script, args.mode), env)
    if "Traceback (most recent call last)" in said:
        raise SystemExit("FAIL: a step of the installer crashed")
    if args.mode == "app" and WINDOWS:   # the installer asks the person to open the app
        WINDOW.append(subprocess.Popen([str(window_program(LOCAL / "Poolhouse"))], stdin=subprocess.DEVNULL))


def window_gave_up() -> bool:
    return bool(WINDOW) and WINDOW[0].poll() is not None


def show_the_daemon_the_window_started() -> None:
    """The window ended without a daemon: start the program it starts, and say how long that takes and what it prints."""
    program = LOCAL / "Programs" / "poolhouse" / "poolhouse-headless.exe"
    out = Path(tempfile.mkdtemp()) / "daemon.txt"
    began = time.monotonic()
    with out.open("w", encoding="utf-8") as sink:
        child = subprocess.Popen([str(program), "--port", "8770", "--root", str(HOME / ".poolhouse" / "traind"), "--no-browser"],
                                 stdin=subprocess.DEVNULL, stdout=sink, stderr=subprocess.STDOUT)
        up = None
        while time.monotonic() - began < 600 and child.poll() is None and not up:
            time.sleep(3)
            up = ours()
        took = time.monotonic() - began
        child.terminate()
    say(f"the window's daemon, started by hand: {'answered' if up else 'did not answer'} after {took:.0f} s (the window waits 60 s)")
    say(out.read_text(encoding="utf-8", errors="replace")[-6000:])


def ours() -> str | None:
    """What listens on the port, when the daemon that answers is this install's. On Windows the daemon runs in WSL and the Windows side
    of the port is WSL's relay, so there the launcher's authenticated look afterwards says whose it is."""
    said = listener()
    if "ml-stack" in said or "ml_stack" in said or not health():
        return None
    return (said or "WSL's relay") if WINDOWS or "poolhouse" in said.lower() else None


def verify(args: argparse.Namespace) -> None:
    say("\n== the upgraded install")
    if WINDOW and not wait_until(ours, seconds=150, unless=window_gave_up):
        show_the_daemon_the_window_started()
        raise SystemExit("FAIL: the window ended without a daemon on the port")
    wait_for("Poolhouse serves on the port, with no command run for it", ours, seconds=900)
    say(f"listening: {listener()}")
    wait_for("ml-stack is gone", lambda: not old_traces() and not old_processes(), seconds=120)
    missing = [part for part in KEPT if not (HOME / part).is_file()]
    if missing:
        raise SystemExit(f"FAIL: the upgrade removed what the person made: {missing}")
    say("ok: what the person made is still there")
    if not starts_at_login("poolhouse"):
        raise SystemExit("FAIL: ml-stack started at login and the upgraded install does not")
    say("ok: it starts at login, as ml-stack did")
    if args.mode == "app":
        if WINDOWS:
            said = run([str(LOCAL / "Programs" / "poolhouse" / "poolhouse-headless.exe"), "--no-browser"], seconds=600)
            if "already running" not in said:
                raise SystemExit("FAIL: the app's launcher does not recognise the daemon as its own")
        return
    python = str(new_python(args.mode))
    said = run([python, "-m", "poolhouse.fleet.launch", "--no-browser"], seconds=600)
    if "already running" not in said:
        raise SystemExit("FAIL: the installed launcher does not recognise the daemon as its own")
    for module in ("poolhouse.doctor", "poolhouse.installed"):
        if "Traceback (most recent call last)" in run([python, "-m", module], check=False, seconds=600):
            raise SystemExit(f"FAIL: {module} crashed")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("mode", choices=("headless", "app"))
    ap.add_argument("--ref", default="", help="the commit the headless installer installs")
    ap.add_argument("--repo", default="adammikulis/poolhouse")
    ap.add_argument("--bundle", default="", help="the built zip the app installer installs")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # an installer's output holds more than a Windows console's code page
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("this installs and removes real programs of the account that runs it: it runs on a CI runner only")
    if (args.mode == "headless" and not args.ref) or (args.mode == "app" and not args.bundle):
        raise SystemExit("headless needs --ref, app needs --bundle")
    with tempfile.TemporaryDirectory(prefix="old-release-") as work:
        install_old(args.mode, Path(work))
    upgrade(args)
    verify(args)
    say("\nPASS: ml-stack 0.2.1 upgraded to this tree and the upgraded install works")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
