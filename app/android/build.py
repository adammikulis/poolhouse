"""Build and check the phone's app under the CPU broker.

    python app/android/build.py            the checks (:core, :llm) and the debug APK
    python app/android/build.py test       the checks only
    python app/android/build.py lint       the checks, Android lint and the debug APK
    python app/android/build.py release    the checks and the release APK (ANDROID_SIGNING_STORE and ANDROID_SIGNING_PASSWORD)
    python app/android/build.py --home DIR ...   keep Gradle, its cache and the debug key in DIR instead

The app is the Tauri app of `app/src-tauri` built for Android: its Gradle project is `app/src-tauri/gen/android`, which also holds
`:core`, `:llm` and the phone's plugin (`app/android/phone`). The APK is built by the Tauri command line, which compiles the Rust
half for the phone and runs that project's Gradle. Before it, `python_bundle.py` makes the Python the phone's daemon runs (CPython for
Android, this checkout's `poolhouse` and its packages), which the APK carries.

Needed, and found on the computer or else fetched the first time (`android_tools.py`): an Android SDK with the packages of
`android_tools.BUILD` (the NDK among them), a JDK 25 or newer (`android_tools.JDK_MIN`), Gradle, the Tauri command line, and Rust
`android_tools.RUST` with its Android target. Each fetch is a pinned release checked against its SHA-256 (Rust: by `rustup`, against
the release's own sums), kept in the build's own folder below; an SDK, JDK or Rust of yours is used as it is and never written to.
Nothing is fetched when downloads are switched off (`POOLHOUSE_INSTALL_AT_NEED=off`, or a LAN-only download source in Settings): the
build then names what is missing.

Gradle, the SDK, JDK, Rust and Tauri command line it fetched, their caches and the debug signing key live in the account's cache
folder (`~/.cache/poolhouse-android`, on Windows `%LOCALAPPDATA%\\poolhouse-android`), so a later build can update the app it
installed; --home, GRADLE_USER_HOME or ANDROID_USER_HOME move them. Never into Poolhouse's state folder: it holds thousands of
files there, which breaks the programs that walk the state, so such a place is refused.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TAURI = ROOT / "app" / "src-tauri"
PROJECT = TAURI / "gen" / "android"
sys.path[:0] = [str(HERE)]

import android_tools as tools  # noqa: E402
import python_bundle  # noqa: E402
from android_tools import BUILD_TOOLS, COMPILE_SDK, JDK_MIN, Missing, checked  # noqa: E402,F401

GRADLE_VERSION = "9.8.1"
GRADLE = tools.Archive(f"https://services.gradle.org/distributions/gradle-{GRADLE_VERSION}-bin.zip",
                       "dce76f55f8e251a3a1f130eb120f30b3d271de2b76c9b0729d316b5a1b6dc01f")
WORKERS = 3
CHECKS = [":core:test", ":llm:testDebugUnitTest"]
TASKS = {"test": CHECKS, "lint": [*CHECKS, ":llm:lintDebug"],
                "debug": CHECKS, "release": CHECKS}
"""What Gradle runs on its own; the APK of `APP` follows, built by the Tauri command line."""
APP = {"debug": ["--debug"], "lint": ["--debug"], "release": []}
TARGET = "aarch64"
PYTHON = PROJECT / "app" / "src" / "python"
"""Where the APK takes the phone's Python from (`app/build.gradle.kts`)."""
APK = {"debug": "app/build/outputs/apk/universal/debug/app-universal-debug.apk",
       "lint": "app/build/outputs/apk/universal/debug/app-universal-debug.apk",
       "release": "app/build/outputs/apk/universal/release/app-universal-release.apk"}

def sdk_candidates(env: dict[str, str], user: Path) -> list[Path]:
    named = [env[name] for name in ("ANDROID_HOME", "ANDROID_SDK_ROOT") if env.get(name)]
    local = env.get("LOCALAPPDATA")
    return [Path(p) for p in named] or [user / "Library" / "Android" / "sdk", *([Path(local) / "Android" / "Sdk"] if local else []),
                                         user / "Android" / "Sdk"]


def java_major(text: str) -> int:
    """The major version a `java -version` names, or 0."""
    found = re.search(r'version "(\d+)(?:\.(\d+))?', text)
    if not found:
        return 0
    first = int(found.group(1))
    return int(found.group(2) or 0) if first == 1 else first


def find_java(env: dict[str, str]) -> Path:
    """A JDK home of version `JDK_MIN` or newer: JAVA_HOME, macOS's registry, Android Studio's, then the java on PATH."""
    homes = [env.get("JAVA_HOME")]
    if sys.platform == "darwin":
        answer = subprocess.run(["/usr/libexec/java_home", "-v", f"{JDK_MIN}+"], capture_output=True, text=True, check=False)
        homes.append(answer.stdout.strip() if answer.returncode == 0 else None)
        homes.append("/Applications/Android Studio.app/Contents/jbr/Contents/Home")
    if env.get("ProgramFiles"):
        homes.append(str(Path(env["ProgramFiles"]) / "Android" / "Android Studio" / "jbr"))
    if found := shutil.which("javac", path=env.get("PATH")):
        homes.append(str(Path(found).resolve().parents[1]))
    for home in filter(None, homes):
        javac = Path(home) / "bin" / ("javac.exe" if os.name == "nt" else "javac")
        if javac.is_file():
            said = subprocess.run([str(javac.with_name(javac.name.replace("javac", "java"))), "-version"], capture_output=True, text=True,
                                  check=False)
            if java_major(said.stderr + said.stdout) >= JDK_MIN:
                return Path(home)
    raise Missing(f"No JDK {JDK_MIN} or newer was found.")


def find_gradle(env: dict[str, str], store: Path, refused: tools.Refused) -> Path:
    """GRADLE when set, else the pinned release in `store`, fetched and checked the first time."""
    if env.get("GRADLE"):
        return Path(env["GRADLE"])
    binary = store / f"gradle-{GRADLE_VERSION}" / "bin" / ("gradle.bat" if os.name == "nt" else "gradle")
    if not binary.is_file():
        tools.install(tools.fetch(GRADLE, store, refused), store / f"gradle-{GRADLE_VERSION}")
    return binary


def default_home(env: dict[str, str], user: Path) -> Path:
    """Where the build keeps its own files when nothing says otherwise: a folder of its own in the account's cache folder."""
    cache = env.get("LOCALAPPDATA") or env.get("XDG_CACHE_HOME")
    return (Path(cache) if cache else user / ".cache") / "poolhouse-android"


def build_home(asked: Path | None, env: dict[str, str], user: Path, states: list[Path]) -> Path:
    """The build's folder, `asked` or the default. It, GRADLE_USER_HOME and ANDROID_USER_HOME are refused inside a state folder."""
    chosen = (asked or default_home(env, user)).resolve()
    named = [("The build folder", chosen), *((name, Path(env[name]).resolve()) for name in ("GRADLE_USER_HOME", "ANDROID_USER_HOME") if env.get(name))]
    for name, path in named:
        if any(path.is_relative_to(state.resolve()) for state in states):
            raise Missing(f"{name} {path} is inside Poolhouse's state folder, which a build must not fill. Name a folder outside it.")
    return chosen


def folder_for(asked: Path | None, env: dict[str, str]) -> Path:
    """This account's build folder, `asked` or the default, outside every Poolhouse state folder."""
    from poolhouse import accountroots, home

    return build_home(asked, env, Path.home(), [home.home(), accountroots.account_roots()[0]])


def environment(env: dict[str, str], sdk: Path, java: Path, folder: Path) -> dict[str, str]:
    out = {**env, "ANDROID_HOME": str(sdk), "JAVA_HOME": str(java)}
    out.pop("ANDROID_SDK_ROOT", None)
    out.setdefault("GRADLE_USER_HOME", str(folder / "gradle-home"))
    out.setdefault("ANDROID_USER_HOME", str(folder / "android-home"))
    for name in ("GRADLE_USER_HOME", "ANDROID_USER_HOME"):
        Path(out[name]).mkdir(parents=True, exist_ok=True)
    return out


def arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python app/android/build.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("kind", nargs="?", default="debug", choices=sorted(TASKS))
    parser.add_argument("--home", type=Path, help="keep Gradle, its cache and the debug key here instead of ~/.cache/poolhouse-android")
    return parser.parse_args(argv)


def provided(find: Callable[[], Path], provide: Callable[[], Path], what: str) -> Path:
    """What `find` finds on this computer, else what `provide` fetches into the build's own folder, saying so."""
    try:
        return find()
    except Missing as missing:
        print(f"build: {missing} Fetching {what} for this build.", file=sys.stderr, flush=True)
        return provide()


def main(argv: list[str]) -> int:
    asked = arguments(argv)
    kind = asked.kind
    sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
    import testslots

    from poolhouse import provision

    env = dict(os.environ)
    try:
        folder = folder_for(asked.home, env)
        sdk = provided(lambda: tools.find_sdk(sdk_candidates(env, Path.home())),
                       lambda: tools.provide_sdk(folder / "sdk", tools.BUILD, provision.download_refusal), "an Android SDK")
        java = provided(lambda: find_java(env), lambda: tools.provide_java(folder / "jdk", provision.download_refusal), f"a JDK {JDK_MIN}")
        gradle = find_gradle(env, folder / "gradle", provision.download_refusal)
        cli = tools.provide_tauri_cli(folder / "tauri-cli", provision.download_refusal) if kind in APP else None
        rust = tools.provide_rust(folder, env, provision.download_refusal) if kind in APP else {}
    except Missing as missing:
        print(f"build: {missing}", file=sys.stderr)
        return 3
    built = environment(env, sdk, java, folder)
    if cli is not None:
        phone_page(ROOT / "app" / "phone" / "dist")
    with testslots.lease(WORKERS, 1, label="Android build") as admitted:
        workers = min(admitted.workers, WORKERS)
        code = subprocess.run([str(gradle), "--no-daemon", "--console=plain", f"--max-workers={workers}",
                               "-Pkotlin.compiler.execution.strategy=in-process", *TASKS[kind]], cwd=PROJECT,
                              env=built, check=False).returncode
        if code == 0 and cli is not None:
            try:
                python_bundle.build(folder, sdk, rust, PYTHON, provision.download_refusal)
            except Missing as missing:
                print(f"build: {missing}", file=sys.stderr)
                return 3
            if code := tail_library(sdk, built, PYTHON):
                return code
            code = subprocess.run([str(cli), "android", "build", "--apk", "--target", TARGET, "--ci", *APP[kind]], cwd=TAURI,
                                  env=tauri_environment(built, sdk, cli, rust), check=False).returncode
    if code == 0 and kind in APK:
        print(f"build: {PROJECT / APK[kind]}")
    return code


def tail_library(sdk: Path, env: dict[str, str], out: Path) -> int:
    """The Tailscale library the node loads, built for the phone into the package's libraries, with its licences in the assets."""
    tail = ROOT / "app" / "poolhouse-tail"
    done = subprocess.run([sys.executable, str(tail / "tail_build.py"), "android-arm64"], check=False,
                          env={**env, "ANDROID_NDK_HOME": str(sdk / tools.PACKAGES["ndk"].places[0])})
    if done.returncode == 0:
        shutil.copy2(tail / "out" / "android-arm64" / "libpoolhousetail.so", out / "jniLibs" / python_bundle.ABI)
        shutil.copy2(tail / "out" / "android-arm64" / "NOTICES.txt", out / "assets" / "tailscale-notices.txt")
    return done.returncode


def phone_page(out: Path) -> None:
    """The app's page on a phone: the desktop's own shell and components, with `phone-device` and `phone-approvals` ahead of them, and the files it loads."""
    from poolhouse.fleet import page

    web = ROOT / "src" / "poolhouse" / "fleet" / "web"
    shutil.rmtree(out, ignore_errors=True)
    shutil.copytree(ROOT / "src" / "poolhouse" / "ui" / "assets", out / "ui" / "poolhouse-ui")
    shutil.copytree(web, out / "ui" / "static", ignore=shutil.ignore_patterns("components", "shell.html"))
    (out / "index.html").write_text(page.render(("phone-device", "phone-approvals", *page.COMPONENTS)), encoding="utf-8")


def tauri_environment(env: dict[str, str], sdk: Path, cli: Path, rust: dict[str, str]) -> dict[str, str]:
    """What the Tauri command line and the Gradle it runs need: the NDK, the build's own Rust, and `cargo tauri` on PATH."""
    path = os.pathsep.join([str(cli.parent), env.get("PATH", "")])
    return {**env, **rust, "NDK_HOME": str(sdk / tools.PACKAGES["ndk"].places[0]), "PATH": path}


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
