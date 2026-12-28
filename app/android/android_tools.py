"""The programs the Android build, its phone check and the check's emulator need: found on this computer, else fetched the first time they are needed.

Each is a release pinned here by the SHA-256 of its download, taken from the publisher's own address; a download that does not
match is removed and used for nothing. They go into a folder of the build's own (`build.py`'s `--home`), never into a state
folder of Poolhouse and never into an SDK or JDK of the person's: what is found there is used as it is, and what is missing is
put beside it. The Android SDK packages are Google's, under the terms at `SDK_TERMS`; the build says so when it fetches them.

The SDK is laid out as `sdkmanager` lays it out (each package in the folder the SDK expects, with its `source.properties`), from
the packages' own archives, so no licence file is written for the person and no package is installed through Gradle. A package under
another licence than `SDK_LICENCE` (the arm64 system image) is fetched only where a person has already accepted that licence, which
some SDK of this computer records in `licenses/`; else the build says which licence it is.
"""
from __future__ import annotations

import hashlib
import os
import platform
import shutil
import stat
import sys
import tarfile
import time
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

COMPILE_SDK = 37
BUILD_TOOLS = "36.0.0"
SDK_TERMS = "https://developer.android.com/studio/terms"
SDK_LICENCE = "android-sdk-license"
"""The licence Google's listing names for the packages a build needs, the emulator and the x86_64 system image."""
JDK_MIN = 25
"""The oldest JDK the checks run on: the on-device model library (LiteRT-LM) is compiled for Java 25 (class file 69), and the llm module's unit
tests load it on the JVM that runs them. The app itself is built for Java 17 and runs on Android's own runtime."""
JDK_NAME = "temurin-25.0.5_8"
GOOGLE = "https://dl.google.com/android/repository/"
NDK = "29.0.14206865"
"""NDK r29: Google's archives list SHA-1 sums; the SHA-256 pins were taken from archives that matched them."""
RUST = "1.99.0"
"""The Rust the phone's build compiles with, kept with its Android target in the build's own folder (`rustup` with its own home)."""
RUST_TARGET = "aarch64-linux-android"
TEMURIN = "https://github.com/adoptium/temurin25-binaries/releases/download/jdk-25.0.5%2B8/OpenJDK25U-jdk_"


class Missing(Exception):
    """Something the build needs is not on this computer and could not be fetched; the message says what and why."""


@dataclass(frozen=True)
class Archive:
    url: str
    sha256: str

    @property
    def name(self) -> str:
        return urllib.parse.unquote(self.url.rsplit("/", 1)[-1])


Refused = Callable[[], str]
"""Why nothing may be fetched from the internet now, or an empty string."""

PLATFORM = "ns11:platformDetailsType"
GENERIC = "ns5:genericDetailsType"
SYSTEM_IMAGE = "ns12:sysImgDetailsType"


class Package(NamedTuple):
    places: tuple[str, ...]
    """Where the SDK keeps it (any of these will do; the first is where it is put)."""
    archives: dict[str, Archive]
    """Its archive for each system (`any` for all), or for each system and processor (`macos-aarch64`)."""
    path: str
    """The name `sdkmanager` knows it by."""
    kind: str
    """The type of its record, and what that type adds to it."""
    extra: str
    revision: tuple[int, ...]
    display: str
    licence: str = SDK_LICENCE


PACKAGES: dict[str, Package] = {
    "platform": Package((f"platforms/android-{COMPILE_SDK}.0", f"platforms/android-{COMPILE_SDK}"),
                        {"any": Archive(GOOGLE + "platform-37.0_r02.zip", "840b23e827f96e64aea4c89a1194aac3dc5f6bad37edb231c5c795d890330e8d")},
                        f"platforms;android-{COMPILE_SDK}.0",
                        PLATFORM, f'<api-level>{COMPILE_SDK}.0</api-level><extension-level>22</extension-level>'
                        '<base-extension>true</base-extension><layoutlib api="15"/>', (2,), f"Android SDK Platform {COMPILE_SDK}.0"),
    "build-tools": Package((f"build-tools/{BUILD_TOOLS}",),
                           {"windows": Archive(GOOGLE + "build-tools_r36_windows.zip", "aa1095cb14d83e483818a748a2c06faaeb8e601561b06a356a119a1b2ca280d3"),
                            "linux": Archive(GOOGLE + "build-tools_r36_linux.zip", "5d9ac77fb6ff43d9da518a337b4fcf8f9097113df531d99ccefe80ef7ce8250b"),
                            "macos": Archive(GOOGLE + "build-tools_r36_macosx.zip", "04e7f3a72044de4926fa038fa0e251a37bba1e1c3fb8beab6f8401bfd9eb4bf3")},
                           f"build-tools;{BUILD_TOOLS}", GENERIC, "", (36, 0, 0), "Android SDK Build-Tools 36"),
    "platform-tools": Package(("platform-tools",),
                              {"windows": Archive(GOOGLE + "platform-tools_r37.0.4-win.zip", "03970b47fa3fa4115287c1ed1a47226bbee4d7af467abf42b31ddcdbac02722a"),
                               "linux": Archive(GOOGLE + "platform-tools_r37.0.4-linux.zip", "dc3b78d8707b2163a510bc6a4715315e7735df71282d5112544fceeb96ad9ec8"),
                               "macos": Archive(GOOGLE + "platform-tools_r37.0.4-darwin.zip", "afc79bd65189cd57bbd55ee86cecbf5ceac7df986eb44c089fe20b2797112045")},
                              "platform-tools", GENERIC, "", (37, 0, 4), "Android SDK Platform-Tools"),
}
PACKAGES["ndk"] = Package((f"ndk/{NDK}",),
                          {"windows": Archive(GOOGLE + "android-ndk-r29-windows.zip", "4f83a1a87ea0d33ae2b43812ce27b768be949bc78acf90b955134d19e3068f1c"),
                           "linux": Archive(GOOGLE + "android-ndk-r29-linux.zip", "4abbbcdc842f3d4879206e9695d52709603e52dd68d3c1fff04b3b5e7a308ecf"),
                           "macos": Archive(GOOGLE + "android-ndk-r29-darwin.zip", "4c3d649818e575c22c5c4e652fc1f76469889e22fc5a5cd690a76df6652806e7")},
                          f"ndk;{NDK}", GENERIC, "", tuple(int(n) for n in NDK.split(".")), f"NDK (Side by side) {NDK}")
BUILD = ("platform", "build-tools", "platform-tools", "ndk")
"""The packages a build needs (the NDK compiles the app's Rust for the phone); the phone check needs `build-tools` and `platform-tools`."""

EMULATOR_RELEASE = GOOGLE + "emulator-"
PACKAGES["emulator"] = Package(("emulator",), {
    "macos-aarch64": Archive(EMULATOR_RELEASE + "darwin_aarch64-16970787.zip", "9824ef77c4319fe123e6446d9a8b88e49c51eea458ef85986f7fc309499ee3ac"),
    "macos-x64": Archive(EMULATOR_RELEASE + "darwin_x64-16970787.zip", "fd9bcc7b35946e86f85d6b989db71d05830e0b97692c89a29da426225cc97395"),
    "windows-x64": Archive(EMULATOR_RELEASE + "windows_x64-16970787.zip", "d069eab462ea1da4a18e21b0887c4f95ea240ffba26a1760db056a6f1b0c0338"),
    "linux-x64": Archive(EMULATOR_RELEASE + "linux_x64-16970787.zip", "a4405349d8a9c52136ab7861e5331dc40e85574bd91cb8889a298a2ff4c52e26")},
    "emulator", GENERIC, "", (37, 3, 10), "Android Emulator")

IMAGE_API = f"{COMPILE_SDK}.0"
IMAGES = {"aarch64": ("arm64-v8a", Archive(GOOGLE + "sys-img/google_apis/arm64-v8a-37.0_r08.zip", "a805271ba138841e1b960c0ffca3c54d4fd1165262db7a3c390063c08fbe61fc"), "android-sdk-arm-dbt-license"),
          "x64": ("x86_64", Archive(GOOGLE + "sys-img/google_apis/x86_64-37.0_r08.zip", "75ed072b88f9bb7edde0e3d22427deddbdad8be168b058a79269b55de40f6f25"), SDK_LICENCE)}
"""The system image the emulator boots, by the computer's processor: its ABI, archive and licence. The x86_64 one runs the app's arm64
library through the image's own translation."""


def system_image(processor: str) -> Package:
    """The system image package for a computer whose processor is `processor` (`aarch64` or `x64`)."""
    abi, archive, licence = IMAGES[processor]
    record = (f"<api-level>{IMAGE_API}</api-level><extension-level>22</extension-level><base-extension>true</base-extension>"
              "<tag><id>google_apis</id><display>Google APIs</display></tag><vendor><id>google</id><display>Google Inc.</display></vendor>"
              f"<abi>{abi}</abi>")
    return Package((f"system-images/android-{IMAGE_API}/google_apis/{abi}",), {"any": archive},
                   f"system-images;android-{IMAGE_API};google_apis;{abi}", SYSTEM_IMAGE, record, (8,),
                   f"Google APIs {abi} System Image", licence)


EMULATOR = ("platform", "build-tools", "platform-tools", "emulator", "system-image")
"""What the phone check's emulator needs: the emulator, an image to boot and the SDK tools it is driven with."""

TAURI_RELEASE = "https://github.com/tauri-apps/tauri/releases/download/tauri-cli-v2.13.1/cargo-tauri-"
TAURI_CLIS = {("windows", "x64"): Archive(TAURI_RELEASE + "x86_64-pc-windows-msvc.zip", "b4ecddd30c3150e0c9ca829a2b65d8c56e03adfb94bb9bb2437cafb2c0b32f3c"),
              ("windows", "aarch64"): Archive(TAURI_RELEASE + "aarch64-pc-windows-msvc.zip", "95933c3b7efdba394e3033bf2af12e31ad00f3757dea190cb01ecf9a16c49d27"),
              ("linux", "x64"): Archive(TAURI_RELEASE + "x86_64-unknown-linux-gnu.tgz", "a7ce5f42f83c7c6d943b64497969a36d496ca7a10f5be1c4e231e4c29684a245"),
              ("linux", "aarch64"): Archive(TAURI_RELEASE + "aarch64-unknown-linux-gnu.tgz", "2b90893a29fee1ea98a45220aac18fea5cd3ad3e01250269292942cf86a4e115"),
              ("macos", "x64"): Archive(TAURI_RELEASE + "x86_64-apple-darwin.zip", "e6e9fbb485e76150007e0977da7739195d1ff001b1eb9d0c59449871db4f9bc7"),
              ("macos", "aarch64"): Archive(TAURI_RELEASE + "aarch64-apple-darwin.zip", "226c0e0983c7f94df459997f673a8a118c63771b0175f6acf5a21b9307f2f468")}
"""The Tauri command line that builds the app for the phone, one program in each archive. 2.13.1 is the first whose Android build
copies the app's library where Windows refuses a symbolic link (without Developer Mode, a machine-wide setting)."""

JDKS = {("windows", "x64"): Archive(TEMURIN + "x64_windows_hotspot_25.0.5_8.zip", "636bdc13dc649ddc7d5921c5c7d23cca6e44fd19d662b45cc9c02135a6c96c42"),
        ("linux", "x64"): Archive(TEMURIN + "x64_linux_hotspot_25.0.5_8.tar.gz", "68982529869257d0ee6b824ec5aa270ff8b118bb438670da0b97ebdab178d7fb"),
        ("linux", "aarch64"): Archive(TEMURIN + "aarch64_linux_hotspot_25.0.5_8.tar.gz", "bb5b2ded252f21c6090cf780b0a408ad0d83bbb557e702955643557f13231880"),
        ("macos", "x64"): Archive(TEMURIN + "x64_mac_hotspot_25.0.5_8.tar.gz", "32cd4d2151c91aa00d0fc911edfd05245ed40fa6b1aa894d5f35c928cd67a59d"),
        ("macos", "aarch64"): Archive(TEMURIN + "aarch64_mac_hotspot_25.0.5_8.tar.gz", "36dc14d797aaff6d89aab302cd053fdba6207dfdcf772052fa7b023a94b0e857")}


def system() -> str:
    return {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")


def machine() -> str:
    return "aarch64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"


PACKAGES["system-image"] = system_image(machine())


def digest(path: Path) -> str:
    hashed = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            hashed.update(block)
    return hashed.hexdigest()


def checked(archive: Path, sha256: str) -> Path:
    found = digest(archive)
    if found != sha256:
        archive.unlink()
        raise Missing(f"The download {archive.name} has the SHA-256 {found}, not the pinned {sha256}; it was removed.")
    return archive


def fetch(archive: Archive, folder: Path, refused: Refused) -> Path:
    """The archive in `folder`, checked against its pinned SHA-256: the copy there if it matches, else downloaded."""
    target = folder / archive.name
    if target.is_file() and digest(target) == archive.sha256:
        return target
    if why := refused():
        raise Missing(f"{archive.name} is not on this computer and is not downloaded: {why}.")
    folder.mkdir(parents=True, exist_ok=True)
    print(f"build: downloading {archive.url}", file=sys.stderr, flush=True)
    partial = target.with_name(target.name + f".part-{os.getpid()}")
    try:
        urllib.request.urlretrieve(archive.url, partial)  # noqa: S310 - a pinned https address
    except OSError as failed:
        partial.unlink(missing_ok=True)
        raise Missing(f"{archive.url} could not be downloaded: {failed}.") from failed
    partial.replace(target)
    return checked(target, archive.sha256)


def extract(archive: Path, into: Path) -> Path:
    """The one folder at the top of the archive, unpacked into `into` with the permissions the archive records."""
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as packed:
            packed.extractall(into)  # noqa: S202 - zipfile drops any path that leaves `into`
            for entry in packed.infolist():
                mode = entry.external_attr >> 16
                if stat.S_ISREG(mode) and mode & 0o111:
                    (into / entry.filename).chmod(mode & 0o777)
    else:
        with tarfile.open(archive) as packed:
            packed.extractall(into, filter="data")
    tops = list(into.iterdir())
    if len(tops) != 1 or not tops[0].is_dir():
        raise Missing(f"{archive.name} does not hold one folder at its top.")
    return tops[0]


def move(source: Path, place: Path) -> None:
    """Rename a folder just unpacked. Windows refuses for a few seconds while a scanner or indexer still holds a file in it."""
    for waited in range(40):
        try:
            source.replace(place)
            return
        except PermissionError:
            if waited == 39 or place.exists():
                raise
            time.sleep(0.5)


def install(archive: Path, place: Path) -> None:
    """Unpack the archive's top folder to `place`, all at once: a half-unpacked package is never left where it is looked for."""
    place.parent.mkdir(parents=True, exist_ok=True)
    work = place.parent / f".{place.name}.part-{os.getpid()}"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    try:
        top = extract(archive, work)
        if not place.exists():
            move(top, place)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    archive.unlink(missing_ok=True)


def lacking(sdk: Path, names: tuple[str, ...]) -> list[str]:
    """The packages of `names` that `sdk` does not hold."""
    return [name for name in names if not any((sdk / place / "package.xml").is_file() for place in PACKAGES[name].places)]


def write_record(folder: Path, package: Package) -> None:
    """The `package.xml` that tells Android's tools what a folder of the SDK is, as `sdkmanager` writes it, minus a licence reference:
    nobody accepts a licence here. The folder holds the package only once this exists."""
    space = ('xmlns:ns2="http://schemas.android.com/repository/android/common/02" xmlns:ns5="http://schemas.android.com/repository/android/generic/02" '
             'xmlns:ns11="http://schemas.android.com/sdk/android/repo/repository2/03" xmlns:ns12="http://schemas.android.com/sdk/android/repo/sys-img2/03" '
             'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"')
    major, minor, micro = (*package.revision, None, None)[:3]
    revision = "".join(f"<{tag}>{n}</{tag}>" for tag, n in (("major", major), ("minor", minor), ("micro", micro)) if n is not None)
    (folder / "package.xml").write_text(
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><ns2:repository {space}><localPackage path="{package.path}" obsolete="false">'
        f'<type-details xsi:type="{package.kind}">{package.extra}</type-details><revision>{revision}</revision><display-name>{package.display}</display-name>'
        "</localPackage></ns2:repository>", encoding="utf-8")


def find_sdk(candidates: list[Path], names: tuple[str, ...] = BUILD) -> Path:
    """The first SDK there is that holds every package of `names`. No licence file is asked for: nothing is installed through Gradle."""
    held = [path for path in candidates if (path / "platforms").is_dir() or (path / "build-tools").is_dir()]
    for sdk in held:
        if not lacking(sdk, names):
            return sdk
    where = ", ".join(map(str, held or candidates))
    raise Missing(f"No Android SDK at {where} holds {', '.join(names)}.")


def archive_for(name: str) -> Archive:
    """The archive of `PACKAGES[name]` for this computer."""
    package = PACKAGES[name]
    found = package.archives.get(f"{system()}-{machine()}") or package.archives.get(system()) or package.archives.get("any")
    if found is None:
        raise Missing(f"No {package.display} is pinned for {system()} on {machine()}.")
    return found


def provide_sdk(root: Path, names: tuple[str, ...], refused: Refused, accepted_in: list[Path] | None = None) -> Path:
    """The SDK in `root`, with each package of `names` it lacks fetched and laid out where the SDK keeps it. A licence other than
    `SDK_LICENCE` must be recorded as accepted by `root` or one of `accepted_in`."""
    todo = lacking(root, names)
    for licence in sorted({PACKAGES[name].licence for name in todo} - {SDK_LICENCE}):
        if not any((sdk / "licenses" / licence).is_file() for sdk in [root, *(accepted_in or [])]):
            needing = ", ".join(PACKAGES[name].display for name in todo if PACKAGES[name].licence == licence)
            raise Missing(f"{needing} is under the licence `{licence}`, which nobody on this computer has accepted. Accept it once in "
                          f"Android Studio's SDK Manager or with `sdkmanager --licenses` ({SDK_TERMS}), then run this again.")
    if todo:
        print(f"build: the Android SDK packages {', '.join(todo)} are Google's, under {SDK_TERMS}", file=sys.stderr, flush=True)
    for name in todo:
        package = PACKAGES[name]
        install(fetch(archive_for(name), root / ".downloads", refused), root / package.places[0])
        write_record(root / package.places[0], package)
    return root


def java_home_in(folder: Path) -> Path:
    return folder / "Contents" / "Home" if system() == "macos" else folder


def provide_java(root: Path, refused: Refused) -> Path:
    """A JDK home of `JDK_MIN` or newer: the pinned Temurin release in `root`, fetched the first time."""
    archive = JDKS.get((system(), machine()))
    if archive is None:
        raise Missing(f"No JDK {JDK_MIN} was found, and none is pinned for {system()} on {machine()}. Set JAVA_HOME.")
    home = java_home_in(root / JDK_NAME)
    if (home / "bin" / ("javac.exe" if os.name == "nt" else "javac")).is_file():
        return home
    install(fetch(archive, root / ".downloads", refused), root / JDK_NAME)
    return home


def provide_tauri_cli(root: Path, refused: Refused) -> Path:
    """The pinned `cargo-tauri` in `root`, fetched the first time. Its archive holds the program and its licences, no folder."""
    archive = TAURI_CLIS.get((system(), machine()))
    if archive is None:
        raise Missing(f"No Tauri command line is pinned for {system()} on {machine()}.")
    name = "cargo-tauri.exe" if system() == "windows" else "cargo-tauri"
    version = archive.url.split("tauri-cli-v", 1)[1].split("/", 1)[0]
    program = root / version / name
    if program.is_file():
        return program
    packed = fetch(archive, root / ".downloads", refused)
    program.parent.mkdir(parents=True, exist_ok=True)
    partial = program.with_name(name + f".part-{os.getpid()}")
    if packed.name.endswith(".zip"):
        with zipfile.ZipFile(packed) as opened, opened.open(name) as source, partial.open("wb") as target:
            shutil.copyfileobj(source, target)
    else:
        with tarfile.open(packed) as opened:
            member = opened.extractfile(name)
            if member is None:
                raise Missing(f"{packed.name} does not hold {name}.")
            with member, partial.open("wb") as target:
                shutil.copyfileobj(member, target)
    partial.chmod(0o755)
    partial.replace(program)
    packed.unlink(missing_ok=True)
    return program


def rust_environment(root: Path) -> dict[str, str]:
    """The variables that make `rustup` and `cargo` use the build's own Rust in `root`, never the account's own toolchains."""
    return {"RUSTUP_HOME": str(root / "rustup"), "CARGO_HOME": str(root / "cargo"), "RUSTUP_TOOLCHAIN": RUST}


def provide_rust(root: Path, env: dict[str, str], refused: Refused) -> dict[str, str]:
    """`RUST` with its Android target in `root`, installed by the `rustup` on PATH (which checks what it downloads) the first time.

    The account's own `RUSTUP_HOME` and `CARGO_HOME` are never written: this Rust has homes of its own."""
    own = rust_environment(root)
    rustup = shutil.which("rustup", path=env.get("PATH"))
    if rustup is None:
        raise Missing("The phone's build needs rustup, the Rust installer, on PATH; it is not there.")
    stdlib = Path(own["RUSTUP_HOME"]) / "toolchains"
    held = any((folder / "lib" / "rustlib" / RUST_TARGET).is_dir() for folder in stdlib.glob(f"{RUST}-*")) if stdlib.is_dir() else False
    if not held:
        if why := refused():
            raise Missing(f"Rust {RUST} for {RUST_TARGET} is not on this computer and is not downloaded: {why}.")
        for name in ("RUSTUP_HOME", "CARGO_HOME"):
            Path(own[name]).mkdir(parents=True, exist_ok=True)
        import subprocess  # noqa: PLC0415 - only a first build installs Rust

        done = subprocess.run([rustup, "toolchain", "install", RUST, "--profile", "minimal", "--target", RUST_TARGET, "--no-self-update"],
                              env={**env, **own}, check=False)
        if done.returncode != 0:
            raise Missing(f"rustup could not install Rust {RUST} for {RUST_TARGET}.")
    return own
