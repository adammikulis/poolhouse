"""Build the debug harness APK around the Android library, without Gradle, and run it on a named emulator or phone.

    python app/poolhouse-tail/tail_build.py android-arm64
    python app/poolhouse-tail/harness/android.py                          build the APK
    python app/poolhouse-tail/harness/android.py --adb ADB --serial S     also install it, run it, print its lines and remove it

The SDK and JDK are the app build's own (found, else fetched into its folder); the APK is signed with a debug key made here.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PACKAGE_DIR = HERE.parent
ROOT = PACKAGE_DIR.parents[1]
sys.path[:0] = [str(PACKAGE_DIR), str(ROOT / "app" / "android"), str(ROOT / "src")]

import android_tools as tools  # noqa: E402
import tail_build  # noqa: E402

APP = "app.poolhouse.tailspike"
OUT = PACKAGE_DIR / "out" / "harness"


def app_build() -> object:
    """`app/android/build.py`, for where it finds the SDK and the JDK."""
    spec = importlib.util.spec_from_file_location("android_app_build", ROOT / "app" / "android" / "build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(*command: object) -> None:
    subprocess.run([str(part) for part in command], check=True)


def build() -> Path:
    from poolhouse import provision

    app, env = app_build(), dict(os.environ)
    folder = app.default_home(env, Path.home())
    sdk = app.provided(lambda: tools.find_sdk([folder / "sdk", *app.sdk_candidates(env, Path.home())]),
                       lambda: tools.provide_sdk(folder / "sdk", tools.BUILD, provision.download_refusal), "an Android SDK")
    java = app.provided(lambda: app.find_java(env), lambda: tools.provide_java(folder / "jdk", provision.download_refusal), "a JDK")
    built = sdk / "build-tools" / tools.BUILD_TOOLS
    android_jar = next(jar for place in tools.PACKAGES["platform"].places if (jar := sdk / place / "android.jar").is_file())
    libraries = PACKAGE_DIR / "out" / "android-arm64"
    if not (libraries / "libpoolhousetail.so").is_file():
        raise tools.Missing("Build the library first: python app/poolhouse-tail/tail_build.py android-arm64")
    shutil.rmtree(OUT, ignore_errors=True)
    (OUT / "classes").mkdir(parents=True)
    (OUT / "lib" / "arm64-v8a").mkdir(parents=True)
    shutil.copy2(libraries / "libpoolhousetail.so", OUT / "lib" / "arm64-v8a")
    run(tail_build.ndk_compiler(tail_build.newest_ndk(env, Path.home())), "-shared", "-fPIC", "-O2", "-Wl,-z,max-page-size=16384",
        "-I", libraries, "-L", libraries, "-o", OUT / "lib" / "arm64-v8a" / "libtailshim.so", HERE / "android" / "shim.c",
        "-lpoolhousetail")
    run(java / "bin" / "javac", "--release", "17", "-classpath", android_jar, "-d", OUT / "classes", HERE / "android" / "Spike.java")
    os.environ["JAVA_HOME"] = str(java)
    run(built / "d8", "--lib", android_jar, "--output", OUT, *sorted((OUT / "classes").rglob("*.class")))
    run(built / "aapt2", "link", "-o", OUT / "unaligned.apk", "--manifest", HERE / "android" / "AndroidManifest.xml", "-I", android_jar)
    with zipfile.ZipFile(OUT / "unaligned.apk", "a") as apk:
        apk.write(OUT / "classes.dex", "classes.dex", zipfile.ZIP_DEFLATED)
        for library in sorted((OUT / "lib").rglob("*.so")):
            apk.write(library, library.relative_to(OUT).as_posix(), zipfile.ZIP_STORED)
    run(built / "zipalign", "-f", "-P", "16", "4", OUT / "unaligned.apk", OUT / "spike.apk")
    key = PACKAGE_DIR / "out" / "debug.keystore"
    if not key.is_file():
        run(java / "bin" / "keytool", "-genkeypair", "-keystore", key, "-storepass", "android", "-keypass", "android", "-alias",
            "debug", "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000", "-dname", "CN=Poolhouse spike")
    run(built / "apksigner", "sign", "--ks", key, "--ks-pass", "pass:android", OUT / "spike.apk")
    return OUT / "spike.apk"


def on_device(adb: str, serial: str, apk: Path) -> int:
    device = [adb, "-s", serial]
    run(*device, "install", "-r", apk)
    try:
        run(*device, "logcat", "-c")
        run(*device, "shell", "am", "start", "-W", "-n", f"{APP}/.Spike")
        deadline = time.monotonic() + 150
        while True:
            said = subprocess.run([*device, "logcat", "-d", "-s", "PHTAIL:*", "AndroidRuntime:E", "DEBUG:F"], capture_output=True,
                                  text=True, check=True).stdout
            if "PHTAIL  : done" in said or "FATAL" in said or time.monotonic() > deadline:
                break
            time.sleep(2)
        print(said)
        return 0 if "sign-in link: at " in said and "PHTAIL  : closed" in said else 1
    finally:
        run(*device, "uninstall", APP)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python app/poolhouse-tail/harness/android.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--adb")
    parser.add_argument("--serial", help="the one device to use")
    args = parser.parse_args(argv)
    try:
        apk = build()
    except tools.Missing as missing:
        print(f"harness: {missing}", file=sys.stderr)
        return 3
    print(f"harness: {apk} ({apk.stat().st_size} bytes)")
    return on_device(args.adb, args.serial, apk) if args.adb and args.serial else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
