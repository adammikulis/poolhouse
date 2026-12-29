"""The build of the Tailscale library (`tsnet` as a C shared library) for the systems the pool node runs on.

    python app/poolhouse-tail/tail_build.py macos-arm64 android-arm64 windows-amd64
    python app/poolhouse-tail/tail_build.py host --out DIR        this computer's library and notices, into DIR
    python app/poolhouse-tail/tail_build.py test                 the Go tests, offline against a control server in the test
    python app/poolhouse-tail/tail_build.py go -- ARGS...        the pinned Go, in this module, with this build's environment

Beside each library it writes `NOTICES.txt`, the licence texts of everything linked into it, which ships wherever the library does.
Go and Zig (the C compiler for Windows) are pinned releases checked against their SHA-256, fetched the first time into the
build's own folder; Go's modules are held to `go.sum`. Nothing is written to the person's Go, shell or configuration files. The
Android NDK is the newest one already on the computer, used as it is.

An installed wheel carries this script, the Go source and `android_tools.py` in `poolhouse/_tail` (pyproject.toml).
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(ROOT / "app" / "android"), str(ROOT / "src")]  # HERE: a wheel carries android_tools.py beside this

import android_tools as tools  # noqa: E402

GO_VERSION = "1.27.5"
GO_URL = f"https://go.dev/dl/go{GO_VERSION}."
GO = {("macos", "aarch64"): tools.Archive(GO_URL + "darwin-arm64.tar.gz", "fc3e42ad253316ca380b8c79650e5949a2070035240bcba14020400eef19d2b0"),
      ("linux", "x64"): tools.Archive(GO_URL + "linux-amd64.tar.gz", "174b28eaedab04ef98bf14ee72d24122d14f66fcde618c76028b61d9f88fff91"),
      ("windows", "x64"): tools.Archive(GO_URL + "windows-amd64.zip", "d32fac0b088b92c35df5c230fd5e8a71f3b68c5196c5c53dd349cbcb989e1847")}
ZIG_VERSION = "0.17.1"
ZIG_URL = f"https://ziglang.org/download/{ZIG_VERSION}/zig-"
ZIG = {("macos", "aarch64"): tools.Archive(ZIG_URL + f"aarch64-macos-{ZIG_VERSION}.tar.xz",
                                           "75f1bc7a1e9852f17ec9a0c1895f767c4ec56d46bc8a834920eece1d0359dd8d"),
       ("linux", "x64"): tools.Archive(ZIG_URL + f"x86_64-linux-{ZIG_VERSION}.tar.xz",
                                       "3581863e3cbcfd0fce0efc682ce7e9e93da96668a977791d356a26d2a7e9b17a"),
       ("windows", "x64"): tools.Archive(ZIG_URL + f"x86_64-windows-{ZIG_VERSION}.zip",
                                         "b03f477a1943673e02aca0f570e8030dffd536ce1f45cbc4d3326ec31159562e")}
ANDROID_API = 31
"""The oldest Android the app runs on."""
LIBRARIES = {"macos-arm64": ("darwin", "arm64", "libpoolhousetail.dylib"),
             "linux-amd64": ("linux", "amd64", "libpoolhousetail.so"),
             "android-arm64": ("android", "arm64", "libpoolhousetail.so"),
             "windows-amd64": ("windows", "amd64", "poolhousetail.dll")}
HOST = {"darwin": "macos-arm64", "linux": "linux-amd64", "win32": "windows-amd64"}
"""The target `host` names on each system."""
JOBS = 3


def default_home(env: dict[str, str], user: Path) -> Path:
    """A folder of its own in the account's cache folder: a Go toolchain is thousands of files, which Poolhouse's state must not hold."""
    cache = env.get("LOCALAPPDATA") or env.get("XDG_CACHE_HOME")
    return (Path(cache) if cache else user / ".cache") / "poolhouse-tail"


def pinned(releases: dict[tuple[str, str], tools.Archive], name: str, home: Path, refused: tools.Refused) -> Path:
    """The folder of this computer's pinned release of `name`, fetched and checked the first time."""
    archive = releases.get((tools.system(), tools.machine()))
    if archive is None:
        raise tools.Missing(f"No {name} is pinned for {tools.system()} on {tools.machine()}.")
    place = home / f"{name}-{GO_VERSION if name == 'go' else ZIG_VERSION}"
    if not place.is_dir():
        tools.install(tools.fetch(archive, home / "downloads", refused), place)
    return place


def environment(env: dict[str, str], home: Path, go: Path, refused: str) -> dict[str, str]:
    """What Go runs with: every file it writes under `home`, none of the person's Go settings, and no download when `refused`.
    It asks git nothing: with this HOME git refuses a checkout another account owns, and the build would end there."""
    out = {name: value for name, value in env.items() if not name.startswith(("GO", "CGO_", "TS_", "TSNET_"))}
    own = home / "home"
    own.mkdir(parents=True, exist_ok=True)
    out.update(HOME=str(own), USERPROFILE=str(own), APPDATA=str(own), XDG_CONFIG_HOME=str(own), XDG_CACHE_HOME=str(own),
               GOROOT=str(go), GOPATH=str(home / "gopath"), GOMODCACHE=str(home / "modules"), GOCACHE=str(home / "cache"),
               GOENV="off", GOTOOLCHAIN="local", GOFLAGS="-modcacherw -buildvcs=false", GOMAXPROCS=str(JOBS),
               PATH=os.pathsep.join([str(go / "bin"), env.get("PATH", "")]))
    if refused:
        out.update(GOPROXY="off", GOSUMDB="off")
    return out


def newest_ndk(env: dict[str, str], user: Path) -> Path:
    named = [Path(env[name]) for name in ("ANDROID_NDK_HOME", "ANDROID_NDK_ROOT") if env.get(name)]
    roots = [Path(p) for p in (env.get("ANDROID_HOME"),) if p] + [user / "Library" / "Android" / "sdk", user / "Android" / "Sdk"]
    found = named or sorted((p for root in roots for p in (root / "ndk").glob("*")),
                            key=lambda p: [int(x) for x in p.name.split(".") if x.isdigit()], reverse=True)
    for ndk in found:
        if (ndk / "toolchains" / "llvm" / "prebuilt").is_dir():
            return ndk
    raise tools.Missing("No Android NDK was found.")


def ndk_compiler(ndk: Path) -> Path:
    prebuilt = next((ndk / "toolchains" / "llvm" / "prebuilt").iterdir())
    suffix = ".cmd" if os.name == "nt" else ""
    return prebuilt / "bin" / f"aarch64-linux-android{ANDROID_API}-clang{suffix}"


def target_environment(base: dict[str, str], target: str, home: Path, refused: tools.Refused) -> dict[str, str]:
    goos, goarch, _ = LIBRARIES[target]
    out = {**base, "GOOS": goos, "GOARCH": goarch, "CGO_ENABLED": "1"}
    if goos == "android":
        out["CC"] = str(ndk_compiler(newest_ndk(dict(os.environ), Path.home())))
        out["CGO_LDFLAGS"] = "-Wl,-z,max-page-size=16384"
    elif goos == "windows":
        zig = pinned(ZIG, "zig", home, refused) / ("zig.exe" if os.name == "nt" else "zig")
        out.update(CC=f"{zig} cc -target x86_64-windows-gnu", CXX=f"{zig} c++ -target x86_64-windows-gnu",
                   ZIG_GLOBAL_CACHE_DIR=str(home / "zig-cache"), ZIG_LOCAL_CACHE_DIR=str(home / "zig-cache"))
    return out


LICENCE_NAMES = ("LICENSE", "LICENCE", "COPYING", "NOTICE", "PATENTS")


def linked_modules(program: str, env: dict[str, str]) -> list[tuple[str, str, Path]]:
    """``(module, version, folder)`` of every module the library of ``env``'s target links, Go's own standard library first."""
    listed = subprocess.run([program, "list", "-deps", "-f", "{{with .Module}}{{if not .Main}}{{.Path}}|{{.Version}}|{{.Dir}}{{end}}{{end}}",
                             "./cshared"], cwd=HERE, env=env, capture_output=True, text=True, check=True, timeout=600).stdout
    found = {tuple(line.split("|")) for line in listed.splitlines() if line}
    standard = ("Go standard library and runtime", GO_VERSION, Path(env["GOROOT"]))
    return [standard, *((name, version, Path(folder)) for name, version, folder in sorted(found))]


def notices_text(modules: list[tuple[str, str, Path]]) -> str:
    parts = ["Poolhouse's Tailscale library links the following Go software. Written by `tail_build.py`.", ""]
    for name, version, folder in modules:
        texts = sorted(p for p in folder.iterdir() if p.is_file() and p.name.split(".")[0].upper() in LICENCE_NAMES)
        if not any(p.name.upper().startswith(("LICENSE", "LICENCE", "COPYING")) for p in texts):
            raise tools.Missing(f"{name} {version} carries no licence file in {folder}.")
        parts += ["=" * 80, f"{name} {version}", "=" * 80]
        for text in texts:
            parts += [text.read_text(encoding="utf-8", errors="replace").rstrip(), ""]
    return "\n".join(parts) + "\n"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python app/poolhouse-tail/tail_build.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", nargs="+", help=f"'test', 'go', 'host', or any of: {', '.join(LIBRARIES)}")
    parser.add_argument("--out", type=Path, help="with one target, the folder for its library and notices instead of out/<target>")
    parser.add_argument("--home", type=Path, help="the build's folder instead of ~/.cache/poolhouse-tail")
    args, rest = parser.parse_known_args(argv)

    from poolhouse import provision

    home = (args.home or default_home(dict(os.environ), Path.home())).resolve()
    try:
        go = pinned(GO, "go", home, provision.download_refusal)
        env = environment(dict(os.environ), home, go, provision.download_refusal())
        program = str(go / "bin" / ("go.exe" if os.name == "nt" else "go"))
        if args.what[0] == "go":
            return subprocess.run([program, *args.what[1:], *rest], cwd=HERE, env=env, check=False).returncode
        if args.what == ["test"]:
            return subprocess.run([program, "test", "-p", str(JOBS), "-count=1", "./..."], cwd=HERE, env=env, check=False).returncode
        targets = [HOST.get(sys.platform, "host") if one == "host" else one for one in args.what]
        if rest or (unknown := [one for one in targets if one not in LIBRARIES]):
            parser.error(f"not a target: {' '.join(rest or unknown)}")
        if args.out and len(targets) > 1:
            parser.error("--out takes one target")
        for target in targets:
            library = (args.out.resolve() if args.out else HERE / "out" / target) / LIBRARIES[target][2]
            to = target_environment(env, target, home, provision.download_refusal)
            code = subprocess.run([program, "build", "-p", str(JOBS), "-trimpath", "-buildmode=c-shared", "-ldflags=-s -w",
                                   "-o", str(library), "./cshared"], cwd=HERE, env=to, check=False).returncode
            if code:
                return code
            (library.parent / "NOTICES.txt").write_text(notices_text(linked_modules(program, to)), encoding="utf-8")
            print(f"build: {library} ({library.stat().st_size} bytes)")
    except tools.Missing as missing:
        print(f"build: {missing}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
