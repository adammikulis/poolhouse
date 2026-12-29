"""CPython and the Poolhouse daemon for the phone: what the app packages so that the phone's node has its own `/ui` routes.

    <out>/assets/python.zip       the standard library and site-packages (poolhouse, psutil, cffi, cryptography, keyring and the rest)
    <out>/assets/python.digest    the zip's SHA-256: the app unpacks it again only when this changes
    <out>/jniLibs/arm64-v8a/      libpython3.14.so, the OpenSSL and SQLite CPython was built with, and `libpoolhouse_python.so`,
                                  which is the interpreter (Android runs only what the package puts in the library folder)

CPython is python.org's Android package and libffi the build CPython's own uses, each pinned here by SHA-256. Every Python package is
the version and digest of `src/poolhouse/requirements.lock`, so the phone runs what a computer runs. Python publishes no Android
wheel for `psutil`, `cffi` or `cryptography`, so the three are compiled here from their source releases with the NDK (and Rust for
`cryptography`, whose Cargo.lock pins its crates), against that CPython. `ladybug` is not built: see `NOT_ON_A_PHONE`.
"""
from __future__ import annotations

import email.parser
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE)]

import android_tools as tools  # noqa: E402
from android_tools import Archive, Missing  # noqa: E402

ABI = "arm64-v8a"
TRIPLE = "aarch64-linux-android"
API = 31
"""The oldest Android the app runs on (`minSdk`)."""
PYTHON = "3.14.11"
SHORT = PYTHON.rsplit(".", 1)[0]
CPYTHON = Archive(f"https://www.python.org/ftp/python/{PYTHON}/python-{PYTHON}-{TRIPLE}.tar.gz",
                  "7d4ee7897a964d7045a4f0938d19491583a5e747165d69ad25dfa038189e8ab4")
"""python.org's embeddable package; the digest is the one its release page states."""
LIBFFI = Archive("https://github.com/beeware/cpython-android-source-deps/releases/download/libffi-3.4.4-3/"
                 f"libffi-3.4.4-3-{TRIPLE}.tar.gz", "9f2c0255ce025c177d44db16174ad5158c7560efe3c7ef0c8c0c64b2196e6a9d")
"""The libffi CPython's own Android build links (`cffi` calls C through it). Its release states no digest: this one is of the
archive as first fetched."""
LOCK = ROOT / "src" / "poolhouse" / "requirements.lock"
PSUTIL_PATCH = HERE / "wheels" / "psutil-android.patch"
LAUNCHER = HERE / "python_launcher.c"
COMPILED = ("psutil", "cffi", "cryptography")
"""Built from their source releases; no Android wheel is published."""
PURE = ("pycparser", "packaging", "keyring", "jaraco-classes", "jaraco-context", "jaraco-functools", "more-itertools")
"""Pure Python, taken as the wheel the lock names."""
HOST_BUILD = ("cffi", "pycparser", "setuptools")
"""What this computer's Python needs so `cryptography`'s build can write its C binding."""
NOT_ON_A_PHONE = ("ladybug",)
"""Locked packages the phone does not carry: `ladybug` (the graph database, C++) is not built for Android, so what keeps a graph
(Studio, its datasets and records, the activity graph) says so on the phone."""
SHARED = ("libpython3.14.so", "libssl_python.so", "libcrypto_python.so", "libsqlite3_python.so")
"""The libraries of python.org's package the interpreter and its modules load by these names."""
INTERPRETER = "libpoolhouse_python.so"
LEFT_OUT = ("test", "idlelib", "tkinter", "turtledemo", "ensurepip", "__pycache__", f"config-{SHORT}-{TRIPLE}", "site-packages", "lib2to3")
"""Parts of the standard library a phone's daemon never runs."""
EPOCH = (2020, 1, 1, 0, 0, 0)
"""Every file in the zip has this time, so the same inputs give the same digest."""


def locked(name: str, lock: Path = LOCK) -> tuple[str, frozenset[str]]:
    """The version of ``name`` the lock pins and every digest it allows."""
    text = lock.read_text(encoding="utf-8")
    block = re.search(rf"(?mi)^{re.escape(name)}==([^ ;\\\n]+)([^\n]*\n(?:    [^\n]*\n)*)", text)
    if not block:
        raise Missing(f"{lock.name} pins no {name}.")
    return block.group(1), frozenset(re.findall(r"--hash=sha256:([0-9a-f]{64})", block.group(2)))


def published(name: str, version: str) -> list[dict]:
    """The files PyPI publishes for this release."""
    with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=60) as answer:
        return list(json.load(answer)["urls"])


def pinned(name: str, folder: Path, refused: tools.Refused, *, source: bool) -> Path:
    """The release file of ``name`` the lock allows: its source archive, or its pure Python wheel; checked, and kept in ``folder``."""
    version, digests = locked(name)
    stem = name.replace("-", "_")
    for held in folder.glob("*") if folder.is_dir() else ():
        wanted = held.name.startswith((f"{stem}-{version}.tar.gz", f"{name}-{version}.tar.gz")) if source else \
            held.name.startswith(f"{stem}-{version}-") and held.name.endswith("-none-any.whl")
        if wanted and tools.digest(held) in digests:
            return held
    if why := refused():
        raise Missing(f"{name} {version} is not on this computer and is not downloaded: {why}.")
    for file in published(name, version):
        kind = file["packagetype"] == "sdist" if source else file["filename"].endswith("-none-any.whl")
        digest = file["digests"]["sha256"]
        if kind and digest in digests:
            return tools.fetch(Archive(file["url"], digest), folder, refused)
    raise Missing(f"PyPI lists no {'source archive' if source else 'pure wheel'} of {name} {version} that the lock's digests allow.")


def unpack(archive: Path, into: Path) -> Path:
    """The archive unpacked into a new, empty ``into``."""
    shutil.rmtree(into, ignore_errors=True)
    into.mkdir(parents=True)
    if archive.name.endswith((".zip", ".whl")):
        with zipfile.ZipFile(archive) as packed:
            packed.extractall(into)  # noqa: S202 - zipfile drops any path that leaves `into`
    else:
        with tarfile.open(archive) as packed:
            packed.extractall(into, filter="data")
    return into


def toolchain(sdk: Path) -> Path:
    """The NDK's LLVM for this computer."""
    found = sorted((sdk / tools.PACKAGES["ndk"].places[0] / "toolchains" / "llvm" / "prebuilt").glob("*"))
    if not found:
        raise Missing(f"The NDK {tools.NDK} of {sdk} holds no compiler for this computer.")
    return found[0] / "bin"


class Phone(NamedTuple):
    """What the three are compiled with and against."""

    bin_: Path
    """The NDK's compilers."""
    prefix: Path
    """CPython for Android: its headers and libraries."""


def clang(bin_: Path) -> str:
    return str(bin_ / (f"{TRIPLE}{API}-clang" + (".cmd" if os.name == "nt" else "")))


def tool(bin_: Path, name: str) -> str:
    return str(bin_ / (name + (".exe" if os.name == "nt" else "")))


FLAGS = ["-O2", "-fPIC", "-D__BIONIC_NO_PAGE_SIZE_MACRO"]
LINK = ["-Wl,--build-id=sha1", "-Wl,--no-rosegment", "-Wl,-z,max-page-size=16384", "-Wl,--no-undefined", "-lm"]
"""The link flags python.org's `android-env.sh` gives an Android extension: it must name every library it uses."""


def run(argv: list[str], **options) -> None:
    done = subprocess.run(argv, check=False, **options)
    if done.returncode != 0:
        raise Missing(f"{Path(argv[0]).name} failed with exit code {done.returncode}.")


def extension(phone: Phone, out: Path, sources: list[Path], extra: list[str]) -> None:
    """One shared library for the phone from ``sources``, linked against CPython for Android."""
    bin_, prefix = phone
    out.parent.mkdir(parents=True, exist_ok=True)
    run([clang(bin_), *FLAGS, "-shared", f"-I{prefix / 'include' / f'python{SHORT}'}", *extra, *map(str, sources),
         f"-L{prefix / 'lib'}", f"-lpython{SHORT}", *LINK, "-o", str(out)])
    run([tool(bin_, "llvm-strip"), str(out)])


def metadata(info: Path, name: str, version: str, requires: tuple[str, ...] = ()) -> None:
    """The record that says which release of a package is installed."""
    info.mkdir(parents=True, exist_ok=True)
    lines = ["Metadata-Version: 2.1", f"Name: {name}", f"Version: {version}", *(f"Requires-Dist: {r}" for r in requires)]
    (info / "METADATA").write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_psutil(source: Path, site: Path, phone: Phone) -> None:
    run(["git", "apply", "-p1", str(PSUTIL_PATCH)], cwd=source)
    version, _ = locked("psutil")
    macros = ["-DPSUTIL_POSIX=1", "-DPSUTIL_LINUX=1", "-DPSUTIL_SIZEOF_PID_T=4", f"-DPSUTIL_VERSION={int(version.replace('.', ''))}",
              "-DPy_LIMITED_API=0x03060000"]
    parts = [p for folder in ("all", "posix", "linux") for p in sorted((source / "psutil" / "arch" / folder).glob("*.c"))]
    extension(phone, site / "psutil" / "_psutil_linux.abi3.so", [source / "psutil" / "_psutil_linux.c", *parts],
              [*macros, f"-I{source}", f"-I{source / 'psutil'}"])
    for module in (source / "psutil").glob("*.py"):
        shutil.copy2(module, site / "psutil" / module.name)
    metadata(site / f"psutil-{version}.dist-info", "psutil", version)


def build_cffi(source: Path, site: Path, phone: Phone, ffi: Path) -> None:
    version, _ = locked("cffi")
    suffix = f".cpython-{SHORT.replace('.', '')}-{TRIPLE}.so"
    extension(phone, site / f"_cffi_backend{suffix}", [source / "src" / "c" / "_cffi_backend.c"],
              ["-DFFI_BUILDING=1", "-DUSE__THREAD=1", "-DHAVE_SYNC_SYNCHRONIZE=1", f"-I{ffi / 'include'}", str(ffi / "lib" / "libffi.a")])
    shutil.copytree(source / "src" / "cffi", site / "cffi", ignore=shutil.ignore_patterns("__pycache__"))
    metadata(site / f"cffi-{version}.dist-info", "cffi", version, ("pycparser",))


def host_python(folder: Path, refused: tools.Refused) -> Path:
    """An interpreter of this computer that has the lock's `cffi`, for the step of `cryptography`'s build that writes C."""
    python = folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    done = folder / "installed"
    text = LOCK.read_text(encoding="utf-8")
    wanted = "".join(re.search(rf"(?mi)^{name}==[^\n]*\n(?:    [^\n]*\n)*", text).group(0) for name in HOST_BUILD)
    if done.is_file() and done.read_text(encoding="utf-8") == wanted and python.is_file():
        return python
    if why := refused():
        raise Missing(f"The build's own cffi is not on this computer and is not downloaded: {why}.")
    shutil.rmtree(folder, ignore_errors=True)
    run([sys.executable, "-m", "venv", str(folder)])
    requirements = folder / "requirements.txt"
    requirements.write_text(wanted, encoding="utf-8")
    run([str(python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--require-hashes", "--only-binary", ":all:",
         "--no-deps", "-r", str(requirements)])
    done.write_text(wanted, encoding="utf-8")
    return python


def build_cryptography(source: Path, site: Path, phone: Phone, host: Path, rust: dict[str, str]) -> None:
    """`cryptography`'s Rust half with cargo, linked to the OpenSSL CPython for Android carries. ``rust`` names cargo's home and folder."""
    bin_, prefix = phone
    version, _ = locked("cryptography")
    env = {**os.environ, **rust}
    target = Path(env["CARGO_TARGET_DIR"])
    upper = TRIPLE.upper().replace("-", "_")
    env.update({
        f"CARGO_TARGET_{upper}_LINKER": clang(bin_), f"CC_{TRIPLE.replace('-', '_')}": clang(bin_),
        f"AR_{TRIPLE.replace('-', '_')}": tool(bin_, "llvm-ar"),
        f"CARGO_TARGET_{upper}_RUSTFLAGS": "-C link-arg=-Wl,-z,max-page-size=16384",
        "PYO3_CROSS_LIB_DIR": str(prefix / "lib" / f"python{SHORT}"), "PYO3_CROSS_PYTHON_VERSION": SHORT, "PYO3_PYTHON": str(host),
        "PYO3_BUILD_EXTENSION_MODULE": "1",
        f"{upper}_OPENSSL_LIB_DIR": str(prefix / "lib"), f"{upper}_OPENSSL_INCLUDE_DIR": str(prefix / "include"),
        "OPENSSL_LIBS": "ssl_python:crypto_python",
    })
    cargo = Path(env["CARGO_HOME"]) / "bin" / ("cargo.exe" if os.name == "nt" else "cargo")
    command = [str(cargo)] if cargo.is_file() else ["rustup", "run", env["RUSTUP_TOOLCHAIN"], "cargo"]
    run([*command, "build", "--release", "--locked", "--target", TRIPLE, "--manifest-path", str(source / "src" / "rust" / "Cargo.toml")],
        env=env, cwd=source)
    shutil.copytree(source / "src" / "cryptography", site / "cryptography", ignore=shutil.ignore_patterns("__pycache__", "*.pyi"))
    bindings = site / "cryptography" / "hazmat" / "bindings" / "_rust.abi3.so"
    shutil.copy2(target / TRIPLE / "release" / "libcryptography_rust.so", bindings)
    run([tool(bin_, "llvm-strip"), str(bindings)])
    metadata(site / f"cryptography-{version}.dist-info", "cryptography", version, ("cffi>=2.0.0",))


def inputs() -> str:
    """What the compiled part is made of: it is compiled again only when one of these changes."""
    said = [CPYTHON.sha256, LIBFFI.sha256, tools.NDK, tools.RUST, str(API), PSUTIL_PATCH.read_text(encoding="utf-8"),
            LAUNCHER.read_text(encoding="utf-8"), Path(__file__).read_text(encoding="utf-8")]
    said += [f"{name}=={locked(name)[0]}" for name in (*COMPILED, *PURE)]
    return hashlib.sha256("\n".join(said).encode()).hexdigest()[:16]


def compiled(home: Path, sdk: Path, rust: dict[str, str], refused: tools.Refused) -> Path:
    """Everything that only changes with the pins, built once: ``site`` (the third-party packages), ``stdlib`` and ``lib`` (the
    libraries of the APK)."""
    work = home / "python" / inputs()
    if (work / "complete").is_file():
        return work
    shutil.rmtree(work, ignore_errors=True)
    downloads = home / "python" / ".downloads"
    bin_ = toolchain(sdk)
    cpython = unpack(tools.fetch(CPYTHON, downloads, refused), work / "cpython")
    ffi = unpack(tools.fetch(LIBFFI, downloads, refused), work / "libffi")
    prefix = cpython / "prefix"
    sources = {name: unpack(pinned(name, downloads, refused, source=True), work / "source" / name) for name in COMPILED}
    sources = {name: next(folder.iterdir()) for name, folder in sources.items()}
    site = work / "site"
    (site / "psutil").mkdir(parents=True)
    phone = Phone(bin_, prefix)
    build_psutil(sources["psutil"], site, phone)
    build_cffi(sources["cffi"], site, phone, ffi)
    build_cryptography(sources["cryptography"], site, phone, host_python(home / "python" / "host", refused),
                       {**rust, "CARGO_TARGET_DIR": str(home / "python" / "cargo-target")})
    for name in PURE:
        with zipfile.ZipFile(pinned(name, downloads, refused, source=False)) as wheel:
            wheel.extractall(site)  # noqa: S202 - zipfile drops any path that leaves `site`
    libraries = work / "lib"
    libraries.mkdir()
    for name in SHARED:
        shutil.copy2(prefix / "lib" / name, libraries / name)
        run([tool(bin_, "llvm-strip"), str(libraries / name)])
    run([clang(bin_), *FLAGS, f"-I{prefix / 'include' / f'python{SHORT}'}", str(LAUNCHER), f"-L{prefix / 'lib'}", f"-lpython{SHORT}",
         "-Wl,-rpath,$ORIGIN", "-pie", *LINK, "-o", str(libraries / INTERPRETER)])
    run([tool(bin_, "llvm-strip"), str(libraries / INTERPRETER)])
    shutil.copytree(prefix / "lib" / f"python{SHORT}", work / "stdlib", ignore=shutil.ignore_patterns(*LEFT_OUT))
    shutil.rmtree(work / "cpython")
    shutil.rmtree(work / "source")
    (work / "complete").write_text("done\n", encoding="utf-8")
    return work


def version(source: Path = ROOT) -> str:
    found = re.search(r'(?m)^version = "([^"]+)"', (source / "pyproject.toml").read_text(encoding="utf-8"))
    if not found:
        raise Missing("pyproject.toml states no version.")
    return found.group(1)


def requirements(source: Path = ROOT) -> tuple[str, ...]:
    """The project's own `dependencies`, without what the phone does not carry or needs only on another system."""
    import tomllib
    said = tomllib.loads((source / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    named = [(re.split(r"[ ;<>=!~\[]", line, maxsplit=1)[0], line) for line in said]
    return tuple(line for name, line in named if name not in (*NOT_ON_A_PHONE, "pywin32"))


def wheel(source: Path = ROOT) -> tuple[tuple[str, ...], dict[str, str]]:
    """What `pyproject.toml` leaves out of a computer's wheel, and the folders of the repository it puts into one."""
    import tomllib
    said = tomllib.loads((source / "pyproject.toml").read_text(encoding="utf-8")).get("tool", {})
    said = said.get("hatch", {}).get("build", {}).get("targets", {}).get("wheel", {})
    return tuple(said.get("exclude", ())), dict(said.get("force-include", {}))


def files(stdlib: Path, site: Path, source: Path = ROOT) -> dict[str, Path]:
    """The zip's entries by name: the standard library, the third-party packages and `poolhouse` as a computer's wheel holds it."""
    lib = f"lib/python{SHORT}"
    packages = f"{lib}/site-packages"
    left_out, put_in = wheel(source)
    out: dict[str, Path] = {}
    folders = [(stdlib, lib), (site, packages), (source / "src" / "poolhouse", f"{packages}/poolhouse"),
               *((source / origin, f"{packages}/{target}") for origin, target in put_in.items())]
    for folder, top in folders:
        for path in folder.rglob("*"):
            relative = path.relative_to(folder)
            if not path.is_file() or "__pycache__" in relative.parts or path.suffix == ".pyc":
                continue
            if path.is_relative_to(source / "src"):
                named = path.relative_to(source).as_posix()
                if any(named == pattern or named.startswith(f"{pattern}/") or fnmatch.fnmatchcase(named, pattern) for pattern in left_out):
                    continue
            out[f"{top}/{relative.as_posix()}"] = path
    return out


def write_zip(path: Path, entries: dict[str, Path], texts: dict[str, str]) -> str:
    """The zip of ``entries`` and ``texts``, the same bytes for the same content; its SHA-256."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as packed:
        for name in sorted({*entries, *texts}):
            info = zipfile.ZipInfo(name, date_time=EPOCH)
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, 0o644 << 16
            packed.writestr(info, texts[name].encode() if name in texts else entries[name].read_bytes())
    return tools.digest(path)


def assemble(work: Path, out: Path, source: Path = ROOT) -> str:
    """``out`` as the Gradle build takes it (`assets`, `jniLibs`), from the compiled ``work`` and this checkout's `poolhouse`;
    the zip's digest."""
    shutil.rmtree(out, ignore_errors=True)
    site = f"lib/python{SHORT}/site-packages"
    info = email.message.Message()
    info["Metadata-Version"], info["Name"], info["Version"] = "2.1", "poolhouse", version(source)
    for line in requirements(source):
        info["Requires-Dist"] = line
    texts = {f"{site}/poolhouse-{version(source)}.dist-info/METADATA": info.as_string()}
    digest = write_zip(out / "assets" / "python.zip", files(work / "stdlib", work / "site", source), texts)
    (out / "assets" / "python.digest").write_text(digest + "\n", encoding="utf-8")
    shutil.copytree(work / "lib", out / "jniLibs" / ABI)
    return digest


def build(home: Path, sdk: Path, rust: dict[str, str], out: Path, refused: tools.Refused) -> str:
    """The bundle of this checkout in ``out``."""
    return assemble(compiled(home, sdk, rust, refused), out)
