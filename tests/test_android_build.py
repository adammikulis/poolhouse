"""app/android/build.py: it finds an SDK, a JDK and Gradle on the computer or fetches each the first time, uses only a download that
matches its pinned SHA-256, writes nothing into an SDK or JDK that is the person's, and fetches nothing when downloads are off."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import stat
import subprocess
import sys
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load():
    spec = importlib.util.spec_from_file_location("android_build", ROOT / "app" / "android" / "build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build = load()
tools = build.tools
NEVER = lambda: ""  # noqa: E731 - downloads are allowed


def sdk_at(root: Path, *places: str) -> Path:
    for place in places:
        (root / place).mkdir(parents=True)
    return root


def test_an_sdk_is_found_only_with_every_package_and_needs_no_licence_file(tmp_path):
    with pytest.raises(build.Missing, match="No Android SDK"):
        tools.find_sdk([tmp_path / "nowhere"])
    sdk = sdk_at(tmp_path / "sdk", "platforms/android-36", "build-tools/36.0.0")
    with pytest.raises(build.Missing, match="platform, build-tools, platform-tools, ndk"):
        tools.find_sdk([sdk])
    for place in (f"platforms/android-{build.COMPILE_SDK}.0", f"build-tools/{build.BUILD_TOOLS}", "platform-tools", f"ndk/{tools.NDK}"):
        (sdk / place).mkdir(parents=True, exist_ok=True)
        (sdk / place / "package.xml").write_text("<repository/>", encoding="utf-8")
    assert tools.find_sdk([tmp_path / "nowhere", sdk]) == sdk
    assert not (sdk / "licenses").exists(), "the build writes nothing into an SDK it finds"


def test_the_sdk_named_by_the_environment_is_the_one_used(tmp_path):
    assert build.sdk_candidates({"ANDROID_HOME": "/opt/sdk"}, tmp_path) == [Path("/opt/sdk")]
    assert build.sdk_candidates({}, tmp_path)[0] == tmp_path / "Library" / "Android" / "sdk"


def test_a_java_version_is_read_from_both_forms():
    assert build.java_major('openjdk version "25.0.2" 2026-01-20') == 25
    assert build.java_major('java version "1.8.0_402"') == 8
    assert build.java_major("no java here") == 0


def test_a_download_that_does_not_match_the_pinned_checksum_is_removed(tmp_path):
    archive = tmp_path / "gradle.zip"
    archive.write_bytes(b"not gradle")
    with pytest.raises(build.Missing, match="not the pinned"):
        build.checked(archive, build.GRADLE.sha256)
    assert not archive.exists()
    archive.write_bytes(b"gradle")
    assert build.checked(archive, hashlib.sha256(b"gradle").hexdigest()) == archive


def test_the_build_keeps_its_caches_and_debug_key_in_its_folder_unless_moved(tmp_path):
    env = build.environment({"ANDROID_SDK_ROOT": "/old"}, tmp_path / "sdk", tmp_path / "jdk", tmp_path / "folder")
    assert env["GRADLE_USER_HOME"] == str(tmp_path / "folder" / "gradle-home")
    assert env["ANDROID_USER_HOME"] == str(tmp_path / "folder" / "android-home")
    assert env["ANDROID_HOME"] == str(tmp_path / "sdk") and "ANDROID_SDK_ROOT" not in env
    moved = build.environment({"GRADLE_USER_HOME": str(tmp_path / "mine")}, tmp_path / "sdk", tmp_path / "jdk", tmp_path / "folder")
    assert moved["GRADLE_USER_HOME"] == str(tmp_path / "mine")


def test_a_build_with_nothing_said_keeps_its_files_in_the_cache_folder_and_never_in_the_state_folder(tmp_path, monkeypatch):
    """The run of `main` itself, stopped where it would fetch Gradle: the folder it would fill is outside every state folder."""
    user, state = tmp_path / "user", tmp_path / "user" / ".poolhouse"
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("USERPROFILE", str(user))
    monkeypatch.setenv("POOLHOUSE_HOME", str(state))
    for name in ("XDG_CACHE_HOME", "LOCALAPPDATA", "GRADLE_USER_HOME", "ANDROID_USER_HOME"):
        monkeypatch.delenv(name, raising=False)
    stores: list[Path] = []

    def stop_here(env, store, refused):
        stores.append(store)
        raise build.Missing("stop here")

    monkeypatch.setattr(tools, "find_sdk", lambda candidates, names=tools.BUILD: tmp_path / "sdk")
    monkeypatch.setattr(build, "find_java", lambda env: tmp_path / "jdk")
    monkeypatch.setattr(build, "find_gradle", stop_here)
    monkeypatch.setattr(sys, "path", list(sys.path))
    assert build.main(["debug"]) == 3
    assert stores == [(user / ".cache" / "poolhouse-android" / "gradle").resolve()]
    assert not stores[0].is_relative_to(state.resolve()) and not state.exists()


def test_a_folder_inside_the_state_folder_is_refused_however_it_is_named(tmp_path):
    state = tmp_path / ".poolhouse"
    assert build.build_home(None, {"XDG_CACHE_HOME": str(tmp_path / "xdg")}, tmp_path, [state]) == (tmp_path / "xdg" / "poolhouse-android").resolve()
    assert build.default_home({"LOCALAPPDATA": str(tmp_path / "local")}, tmp_path) == tmp_path / "local" / "poolhouse-android"
    for asked, env in ((state / "android", {}), (None, {"XDG_CACHE_HOME": str(state)}),
                       (None, {"GRADLE_USER_HOME": str(state / "gradle")}), (tmp_path / "ok", {"ANDROID_USER_HOME": str(state)})):
        with pytest.raises(build.Missing, match="state folder"):
            build.build_home(asked, env, tmp_path, [state])


def package(tmp_path: Path, name: str, top: str, files: dict[str, bytes], modes: dict[str, int] | None = None) -> tools.Archive:
    """A zip with `files` under `top`, reachable by a file address, with the SHA-256 a pin would hold."""
    archive = tmp_path / "served" / name
    archive.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(archive, "w") as packed:
        for path, data in files.items():
            entry = zipfile.ZipInfo(f"{top}/{path}")
            entry.external_attr = ((modes or {}).get(path, 0o644) | stat.S_IFREG) << 16
            packed.writestr(entry, data)
    return tools.Archive(archive.as_uri(), hashlib.sha256(archive.read_bytes()).hexdigest())


def pin_packages(monkeypatch, tmp_path: Path) -> dict[str, tools.Archive]:
    served = {"platform": package(tmp_path, "platform.zip", "android-x", {"source.properties": b"Pkg.Revision=2\n", "android.jar": b"jar"}),
              "build-tools": package(tmp_path, "build-tools.zip", "android-16", {"source.properties": b"Pkg.Revision=36\n", "aapt2": b"aapt"},
                                     {"aapt2": 0o755}),
              "platform-tools": package(tmp_path, "platform-tools.zip", "platform-tools", {"source.properties": b"Pkg.Revision=37\n", "adb": b"adb"},
                                        {"adb": 0o755}),
              "ndk": package(tmp_path, "ndk.zip", "android-ndk-r29", {"source.properties": b"Pkg.Revision=29.0.14206865\n", "ndk-build": b"ndk"})}
    monkeypatch.setattr(tools, "PACKAGES", {name: tools.PACKAGES[name]._replace(archives={"any": served[name]}) for name in served})
    return served


def test_an_sdk_is_laid_out_as_the_sdk_keeps_it_from_pinned_archives_and_then_fetches_nothing(tmp_path, monkeypatch):
    served = pin_packages(monkeypatch, tmp_path)
    sdk = tools.provide_sdk(tmp_path / "own" / "sdk", tools.BUILD, NEVER)
    assert (sdk / "platforms" / f"android-{build.COMPILE_SDK}.0" / "android.jar").read_bytes() == b"jar"
    record = (sdk / "build-tools" / build.BUILD_TOOLS / "package.xml").read_text(encoding="utf-8")
    assert f'path="build-tools;{build.BUILD_TOOLS}"' in record and "<major>36</major>" in record and "licen" not in record.lower()
    assert f'path="platforms;android-{build.COMPILE_SDK}.0"' in (sdk / "platforms" / f"android-{build.COMPILE_SDK}.0" / "package.xml").read_text(encoding="utf-8")
    assert not any(path.name.endswith(".zip") for path in sdk.rglob("*")), "an unpacked archive is not kept"
    assert tools.find_sdk([sdk]) == sdk
    if os.name != "nt":
        assert (sdk / "build-tools" / build.BUILD_TOOLS / "aapt2").stat().st_mode & 0o111
    for archive in served.values():
        Path(urllib.request.url2pathname(urllib.parse.urlparse(archive.url).path)).unlink()
    assert tools.provide_sdk(sdk, tools.BUILD, lambda: "nothing may be fetched") == sdk


def test_an_sdk_package_that_does_not_match_its_pin_is_removed_and_not_unpacked(tmp_path, monkeypatch):
    served = pin_packages(monkeypatch, tmp_path)
    forged = tools.Archive(served["platform"].url, "0" * 64)
    monkeypatch.setitem(tools.PACKAGES, "platform", tools.PACKAGES["platform"]._replace(archives={"any": forged}))
    with pytest.raises(build.Missing, match="not the pinned"):
        tools.provide_sdk(tmp_path / "sdk", tools.BUILD, NEVER)
    assert not (tmp_path / "sdk" / "platforms").exists()
    assert not list((tmp_path / "sdk").rglob("platform.zip"))


def test_nothing_is_fetched_when_downloads_are_off_and_the_message_says_why(tmp_path, monkeypatch):
    pin_packages(monkeypatch, tmp_path)
    with pytest.raises(build.Missing, match="installing at first use is switched off"):
        tools.provide_sdk(tmp_path / "sdk", tools.BUILD, lambda: "installing at first use is switched off (POOLHOUSE_INSTALL_AT_NEED=off)")
    assert not (tmp_path / "sdk").exists()


def test_a_jdk_is_fetched_once_and_its_home_is_where_java_looks(tmp_path, monkeypatch):
    javac = "javac.exe" if os.name == "nt" else "javac"
    jdk = package(tmp_path, "jdk.zip", "jdk-17", {f"bin/{javac}": b"javac"})
    monkeypatch.setattr(tools, "JDKS", {(tools.system(), tools.machine()): jdk})
    monkeypatch.setattr(tools, "java_home_in", lambda folder: folder)
    home = tools.provide_java(tmp_path / "jdk", NEVER)
    assert (home / "bin" / javac).read_bytes() == b"javac"
    assert tools.provide_java(tmp_path / "jdk", lambda: "nothing may be fetched") == home


def test_a_computer_with_an_sdk_of_its_own_gets_the_build_s_sdk_beside_it_never_inside_it(tmp_path, monkeypatch):
    """The path `main` takes: the SDK found is used, the missing one is made in the build's folder, the person's is not written."""
    pin_packages(monkeypatch, tmp_path)
    mine = sdk_at(tmp_path / "mine", "platforms/android-30")
    before = sorted(mine.rglob("*"))
    made = build.provided(lambda: tools.find_sdk([mine]), lambda: tools.provide_sdk(tmp_path / "own", tools.BUILD, NEVER), "an Android SDK")
    assert made == tmp_path / "own" and sorted(mine.rglob("*")) == before
    assert build.provided(lambda: made, lambda: pytest.fail("fetched what was there"), "an Android SDK") == made


def test_the_pins_cover_every_system_the_build_runs_on_and_name_one_sha_256_each():
    for name, package in tools.PACKAGES.items():
        covered = {"platform": {"any"}, "system-image": {"any"}, "emulator": {"windows-x64", "linux-x64", "macos-x64", "macos-aarch64"}}
        assert set(package.archives) == covered.get(name, {"windows", "linux", "macos"}), name
    assert set(tools.IMAGES) == {"aarch64", "x64"}
    assert set(tools.JDKS) == {("windows", "x64"), ("linux", "x64"), ("linux", "aarch64"), ("macos", "x64"), ("macos", "aarch64")}
    every = [*build.tools.JDKS.values(), build.GRADLE, *(image for _, image, _ in tools.IMAGES.values()),
             *(a for name, package in tools.PACKAGES.items() if name != "system-image" for a in package.archives.values())]
    assert all(len(a.sha256) == 64 and a.url.startswith("https://") for a in every)
    assert len({a.sha256 for a in every}) == len(every)
    assert set(tools.TAURI_CLIS) >= {("windows", "x64"), ("linux", "x64"), ("linux", "aarch64"), ("macos", "x64"), ("macos", "aarch64")}
    clis = list(tools.TAURI_CLIS.values())
    assert all(len(a.sha256) == 64 and a.url.startswith("https://github.com/tauri-apps/tauri/releases/download/") for a in clis)
    assert len({a.sha256 for a in clis}) == len(clis)


def test_a_package_under_another_licence_is_fetched_only_where_a_person_accepted_that_licence(tmp_path, monkeypatch):
    pin_packages(monkeypatch, tmp_path)
    monkeypatch.setitem(tools.PACKAGES, "platform-tools", tools.PACKAGES["platform-tools"]._replace(licence="canned-licence"))
    mine = tmp_path / "mine"
    with pytest.raises(build.Missing, match="canned-licence"):
        tools.provide_sdk(tmp_path / "own", tools.BUILD, lambda: pytest.fail("asked to download before the licence"), [mine])
    assert not (tmp_path / "own").exists()
    (mine / "licenses").mkdir(parents=True)
    (mine / "licenses" / "canned-licence").write_text("accepted by a person", encoding="utf-8")
    before = sorted(mine.rglob("*"))
    assert tools.provide_sdk(tmp_path / "own", tools.BUILD, NEVER, [mine]) == tmp_path / "own"
    assert sorted(mine.rglob("*")) == before and not (tmp_path / "own" / "licenses").exists(), "no licence is written for a person"


def test_an_emulator_is_pinned_for_each_computer_by_system_and_processor(monkeypatch):
    for system, machine in (("macos", "aarch64"), ("windows", "x64")):
        monkeypatch.setattr(tools, "system", lambda system=system: system)
        monkeypatch.setattr(tools, "machine", lambda machine=machine: machine)
        assert tools.archive_for("emulator") == tools.PACKAGES["emulator"].archives[f"{system}-{machine}"]
    monkeypatch.setattr(tools, "system", lambda: "linux")
    monkeypatch.setattr(tools, "machine", lambda: "aarch64")
    with pytest.raises(build.Missing, match="pinned for linux on aarch64"):
        tools.archive_for("emulator")


def test_the_tauri_command_line_is_fetched_once_and_only_its_program_is_kept(tmp_path, monkeypatch):
    name = "cargo-tauri.exe" if tools.system() == "windows" else "cargo-tauri"
    archive = tmp_path / "served" / "cargo-tauri.zip"
    archive.parent.mkdir()
    with zipfile.ZipFile(archive, "w") as packed:
        packed.writestr(name, b"tauri")
        packed.writestr("LICENSE-MIT", b"licence")
    pinned = tools.Archive(archive.as_uri(), hashlib.sha256(archive.read_bytes()).hexdigest())
    monkeypatch.setattr(tools, "TAURI_CLIS", {(tools.system(), tools.machine()): tools.Archive(
        "https://example.invalid/tauri-cli-v2.13.1/cargo-tauri.zip", pinned.sha256)})
    monkeypatch.setattr(tools, "fetch", lambda wanted, folder, refused: archive)
    program = tools.provide_tauri_cli(tmp_path / "cli", NEVER)
    assert program == tmp_path / "cli" / "2.13.1" / name and program.read_bytes() == b"tauri"
    assert sorted(p.name for p in program.parent.iterdir()) == [name], "only the program is kept"
    monkeypatch.setattr(tools, "fetch", lambda *a: pytest.fail("fetched what was there"))
    assert tools.provide_tauri_cli(tmp_path / "cli", NEVER) == program


def test_the_phone_s_rust_has_homes_of_its_own_and_the_account_s_are_never_written(tmp_path, monkeypatch):
    """`rustup` installs the pinned Rust and its Android target into the build's folder; RUSTUP_HOME and CARGO_HOME of the account
    are neither read nor written, and nothing is installed when the target is already there or downloads are off."""
    seen: list[dict[str, str]] = []

    def rustup(command, env, check):
        seen.append(env)
        target = Path(env["RUSTUP_HOME"]) / "toolchains" / f"{tools.RUST}-x86_64" / "lib" / "rustlib" / tools.RUST_TARGET
        target.mkdir(parents=True)
        assert command[1:5] == ["toolchain", "install", tools.RUST, "--profile"] and tools.RUST_TARGET in command
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(tools.shutil, "which", lambda name, path=None: "rustup")
    monkeypatch.setattr(subprocess, "run", rustup)
    account = {"PATH": "x", "RUSTUP_HOME": str(tmp_path / "mine" / "rustup"), "CARGO_HOME": str(tmp_path / "mine" / "cargo")}
    with pytest.raises(build.Missing, match="not downloaded: off"):
        tools.provide_rust(tmp_path / "own", account, lambda: "off")
    own = tools.provide_rust(tmp_path / "own", account, NEVER)
    assert own == {"RUSTUP_HOME": str(tmp_path / "own" / "rustup"), "CARGO_HOME": str(tmp_path / "own" / "cargo"), "RUSTUP_TOOLCHAIN": tools.RUST}
    assert seen[0]["RUSTUP_HOME"] == own["RUSTUP_HOME"] and seen[0]["CARGO_HOME"] == own["CARGO_HOME"]
    assert tools.provide_rust(tmp_path / "own", account, lambda: "off") == own and len(seen) == 1
    assert not (tmp_path / "mine").exists()


def test_the_apk_is_built_by_the_tauri_command_line_after_the_checks_with_the_ndk_and_its_own_rust(tmp_path, monkeypatch):
    ran: list[tuple[list[str], Path, dict[str, str]]] = []
    pages: list[Path] = []
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(build, "phone_page", pages.append)   # the real one writes into the checkout
    monkeypatch.setattr(tools, "find_sdk", lambda candidates, names=tools.BUILD: tmp_path / "sdk")
    monkeypatch.setattr(build, "find_java", lambda env: tmp_path / "jdk")
    monkeypatch.setattr(build, "find_gradle", lambda env, store, refused: tmp_path / "gradle")
    monkeypatch.setattr(tools, "provide_tauri_cli", lambda root, refused: tmp_path / "cli" / "cargo-tauri")
    monkeypatch.setattr(tools, "provide_rust", lambda root, env, refused: {"RUSTUP_HOME": "own-rustup", "RUSTUP_TOOLCHAIN": tools.RUST})
    monkeypatch.setattr(build.subprocess, "run", lambda command, cwd, env, check: ran.append((command, cwd, env)) or subprocess.CompletedProcess(command, 0))
    monkeypatch.setattr(build.python_bundle, "build", lambda home, sdk, rust, out, refused: ran.append((["the phone's Python"], out, rust)))
    monkeypatch.setattr(build, "tail_library", lambda sdk, env, out: ran.append((["the Tailscale library"], out, env)) or 0)
    monkeypatch.setenv("DEV_TEST_SLOTS_DIR", str(tmp_path / "slots"))
    assert build.main(["debug", "--home", str(tmp_path / "home")]) == 0
    assert pages == [build.ROOT / "app" / "phone" / "dist"]
    (gradle, gradle_at, _), (python, python_at, _), (library, library_at, _), (tauri, tauri_at, env) = ran
    assert library == ["the Tailscale library"] and library_at == build.PYTHON, "the node's library is packaged beside the Python"
    assert python == ["the phone's Python"] and python_at == build.PYTHON, "the app is packaged with the Python made for it"
    assert gradle[0] == str(tmp_path / "gradle") and gradle[-len(build.CHECKS):] == build.CHECKS and gradle_at == build.PROJECT
    assert tauri[:6] == [str(tmp_path / "cli" / "cargo-tauri"), "android", "build", "--apk", "--target", "aarch64"] and "--debug" in tauri
    assert tauri_at == build.TAURI
    assert env["NDK_HOME"] == str(tmp_path / "sdk" / "ndk" / tools.NDK) and env["RUSTUP_HOME"] == "own-rustup"
    assert env["PATH"].split(os.pathsep)[0] == str(tmp_path / "cli"), "`cargo tauri` is the pinned one"
    assert "org.gradle.vfs.watch=false" in (build.PROJECT / "gradle.properties").read_text(encoding="utf-8").splitlines(), \
        "a Gradle daemon that watches the files misses the replaced bundle and packages the old Python"


def plain_python(script: str, tmp_path: Path, **env: str) -> subprocess.CompletedProcess:
    """`script` on a Python with the standard library and this checkout only (`-I -S`: no site-packages, so no pywin32). Only
    Windows imports pywin32, through `poolhouse.windows_private`, so that module is refused too, and an import chain that reaches
    it fails on every platform, not only on a Windows computer without pywin32."""
    refuse = ("import sys\n"
              "class NoPywin32:\n"
              "    def find_spec(self, name, path=None, target=None):\n"
              "        if name == 'poolhouse.windows_private':\n"
              "            raise ModuleNotFoundError(\"No module named 'ntsecuritycon'\", name='ntsecuritycon')\n"
              "sys.meta_path.insert(0, NoPywin32())\n"
              f"sys.path.insert(0, {str(ROOT / 'src')!r})\n")
    kept = {name: value for name, value in os.environ.items() if not name.startswith("DEV_TEST_")}
    kept.pop("POOLHOUSE_INSTALL_AT_NEED", None)
    return subprocess.run([sys.executable, "-I", "-S", "-c", refuse + script], env={**kept, **env}, cwd=tmp_path,
                          capture_output=True, text=True, timeout=60, check=False)


def test_asking_whether_a_download_is_allowed_needs_no_third_party_package(tmp_path):
    """The build runs on a plain Python (the `android` workflow installs nothing), and asks `poolhouse.provision` before each
    download, which reads this device's saved download source."""
    (tmp_path / "settings.json").write_text('{"download_sources": "lan"}', encoding="utf-8")
    said = plain_python("from poolhouse import provision\nprint(repr(provision.download_refusal()))\n", tmp_path,
                        POOLHOUSE_DAEMON_ROOT=str(tmp_path))
    assert said.returncode == 0, said.stderr
    assert "LAN only" in said.stdout


def test_the_build_reaches_gradle_on_a_plain_python_without_pywin32(tmp_path):
    """The run of `main`: the download check, the folder check and the CPU lease, with the SDK, JDK and Gradle already there."""
    script = ("import subprocess\n"
              "from pathlib import Path\n"
              f"sys.path.insert(0, {str(ROOT / 'app' / 'android')!r})\n"
              "import build\n"
              "build.tools.find_sdk = lambda *a, **k: Path('sdk')\n"
              "build.find_java = lambda env: Path('jdk')\n"
              "build.find_gradle = lambda env, store, refused: Path('stub-gradle')\n"
              "real = subprocess.run\n"
              "def run(command, *a, **k):\n"
              "    if command[0] == 'stub-gradle':\n"
              "        print('gradle', command[-1])\n"
              "        return subprocess.CompletedProcess(command, 0)\n"
              "    return real(command, *a, **k)\n"
              "subprocess.run = run\n"
              "raise SystemExit(build.main(['test', '--home', 'build-home']))\n")
    said = plain_python(script, tmp_path, HOME=str(tmp_path), USERPROFILE=str(tmp_path), POOLHOUSE_HOME=str(tmp_path / "state"),
                        DEV_TEST_SLOTS_DIR=str(tmp_path / "slots"))
    assert said.returncode == 0, said.stderr
    assert f"gradle {build.TASKS['test'][-1]}" in said.stdout


def bundle():
    sys.path[:0] = [str(ROOT / "app" / "android")]
    try:
        import python_bundle
    finally:
        del sys.path[:1]
    return python_bundle


def test_the_phone_carries_every_library_the_daemon_declares_at_the_locks_digests():
    carried = bundle()
    declared = {line.split(">")[0].split("=")[0].split(";")[0].strip() for line in carried.requirements(ROOT)}
    missing = declared - {*carried.COMPILED, *carried.PURE}
    assert not missing, f"the daemon declares {sorted(missing)}, which the phone's Python does not carry"
    for name in (*carried.COMPILED, *carried.PURE):
        version, digests = carried.locked(name)
        assert version and digests, name


def test_the_phones_python_is_the_same_bytes_from_the_same_inputs_and_names_what_it_carries(tmp_path):
    carried = bundle()
    work = tmp_path / "work"
    for place, text in {"stdlib/os.py": "os", "site/psutil/__init__.py": "ps", "site/psutil/__pycache__/x.pyc": "no", "lib/libpython3.14.so": "so"}.items():
        (work / place).parent.mkdir(parents=True, exist_ok=True)
        (work / place).write_text(text, encoding="utf-8")
    source = tmp_path / "source"
    for place in ("src/poolhouse/__init__.py", "src/poolhouse/train/loop.py", "src/poolhouse/fleet/gym_one.py", "contracts/tiers.json"):
        (source / place).parent.mkdir(parents=True, exist_ok=True)
        (source / place).write_text("", encoding="utf-8")
    (source / "pyproject.toml").write_text('[project]\nversion = "9.8"\ndependencies = ["psutil>=7", "ladybug>=0.2", "pywin32; sys_platform == \'win32\'"]\n'
                                           '[tool.hatch.build.targets.wheel]\nexclude = ["src/poolhouse/train", "src/poolhouse/fleet/gym_*.py"]\n'
                                           '[tool.hatch.build.targets.wheel.force-include]\n"contracts" = "poolhouse/contracts/_data"\n', encoding="utf-8")
    first = carried.assemble(work, tmp_path / "one", source)
    assert carried.assemble(work, tmp_path / "two", source) == first
    assert (tmp_path / "one" / "assets" / "python.digest").read_text(encoding="utf-8").strip() == first
    assert (tmp_path / "one" / "jniLibs" / carried.ABI / "libpython3.14.so").is_file()
    with zipfile.ZipFile(tmp_path / "one" / "assets" / "python.zip") as packed:
        names = set(packed.namelist())
        lib = f"lib/python{carried.SHORT}"
        record = packed.read(f"{lib}/site-packages/poolhouse-9.8.dist-info/METADATA").decode()
    assert names == {f"{lib}/os.py", f"{lib}/site-packages/psutil/__init__.py", f"{lib}/site-packages/poolhouse/__init__.py",
                     f"{lib}/site-packages/poolhouse/contracts/_data/tiers.json",
                     f"{lib}/site-packages/poolhouse-9.8.dist-info/METADATA"}, "what a computer's wheel holds, and no more"
    assert "Requires-Dist: psutil>=7" in record and "ladybug" not in record and "pywin32" not in record
