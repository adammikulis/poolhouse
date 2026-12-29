"""Poolhouse's own Android emulator: the phone the app is checked on unless a real one is named (`phone_check.py`).

    python app/android/emulator.py [--home DIR] [--keep-data] [--camera-image FILE]    start it, up until Ctrl-C or SIGTERM
    python app/android/emulator.py --provision                   fetch what is missing and start nothing

The SDK packages are the pinned releases of `android_tools.py`, fetched into the build's folder the first time; the virtual device, adb's
key and the emulator's own files are kept under that folder's `emulator/`, so nothing is written to the person's ~/.android or Android
SDK. Only what this process starts is used and stopped: an adb server on a port of its own, which takes no USB device and looks for no
emulator, and one emulator on a port above the range another adb server searches. The virtual device starts empty unless `--keep-data`.
Its back camera shows a virtual room, or the picture `--camera-image` names, such as a QR code for the app to scan.
"""
from __future__ import annotations

import argparse
import contextlib
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "src")]

import android_tools as tools  # noqa: E402
import build  # noqa: E402

from poolhouse import procscan, provision  # noqa: E402
from poolhouse.lock import only_one  # noqa: E402
from poolhouse.platform import start_process  # noqa: E402
from poolhouse.serve import exit_guard  # noqa: E402
from poolhouse.serve.process import kill_process_tree  # noqa: E402

AVD = "poolhouse-phone"
PORTS = range(5600, 5682, 2)
"""Console ports tried for the emulator (its adb port is the next one): above 5585, where no other adb server looks."""
NO_USB = "poolhouse-emulator-only"
"""The one USB device the private adb server may take. None has this serial, so it takes none."""
BOOT_SECONDS = 600
FLAGS = ("-no-window", "-no-audio", "-no-boot-anim", "-no-snapshot", "-gpu", "swiftshader_indirect")
"""Headless, started cold, drawn in software: it needs no screen and takes none of the computer's GPU."""
DROPPED = ("ANDROID_SERIAL", "ANDROID_SDK_HOME", "ADB_VENDOR_KEYS", "ANDROID_ADB_SERVER_ADDRESS", "ADB_SERVER_SOCKET")
"""The person's own settings that would point adb somewhere else."""
PREPARE = ("input keyevent KEYCODE_WAKEUP", "wm dismiss-keyguard", "svc power stayon true",
           "settings put system screen_off_timeout 2147483647", "settings put global window_animation_scale 0",
           "settings put global transition_animation_scale 0", "settings put global animator_duration_scale 0",
           "settings put global hide_error_dialogs 1")
"""What is done to our own emulator once it has booted: awake, unlocked, no animation, no system error box over the app."""


class Broke(Exception):
    """The emulator did not start or stopped working; the message says how."""


@dataclass(frozen=True)
class Running:
    """The emulator this process started, and how to speak to it."""

    serial: str
    adb: Path
    env: dict[str, str]
    sdk: Path
    log: Path

    def command(self, *args: str) -> list[str]:
        return [str(self.adb), "-s", self.serial, *args]


def program(path: Path) -> Path:
    return path.with_name(path.name + ".exe") if sys.platform == "win32" else path


def provide(home: Path, env: dict[str, str], refused: tools.Refused) -> Path:
    """The SDK holding the emulator and its image: one of this computer's that holds them all (used, never written), else the build's own."""
    found = build.sdk_candidates(env, Path.home())
    try:
        return tools.find_sdk(found, tools.EMULATOR)
    except tools.Missing:
        return tools.provide_sdk(home / "sdk", tools.EMULATOR, refused, found)


def configuration(abi: str) -> dict[str, str]:
    """The virtual phone's `config.ini`: 411 dp wide like a large phone, memory and storage enough for the model on the phone."""
    return {"AvdId": AVD, "avd.ini.displayname": "Poolhouse phone", "avd.ini.encoding": "UTF-8", "PlayStore.enabled": "false",
            "abi.type": abi, "hw.cpu.arch": "arm64" if abi == "arm64-v8a" else abi, "hw.cpu.ncore": "4", "hw.ramSize": "8192",
            "vm.heapSize": "512", "disk.dataPartition.size": "16G", "hw.lcd.width": "1080", "hw.lcd.height": "2400",
            "hw.lcd.density": "420", "hw.camera.back": "virtualscene", "hw.camera.front": "emulated", "hw.gpu.enabled": "yes",
            "hw.gpu.mode": "swiftshader_indirect", "hw.keyboard": "yes", "hw.sdCard": "no", "hw.audioInput": "no",
            "tag.id": "google_apis", "tag.display": "google_apis", "target": f"android-{tools.IMAGE_API}",
            "image.sysdir.1": f"system-images/android-{tools.IMAGE_API}/google_apis/{abi}/"}


def write_avd(base: Path, abi: str) -> Path:
    folder = base / "avd" / f"{AVD}.avd"
    folder.mkdir(parents=True, exist_ok=True)
    (folder.parent / f"{AVD}.ini").write_text(
        f"avd.ini.encoding=UTF-8\npath={folder}\npath.rel=avd/{AVD}.avd\ntarget=android-{tools.IMAGE_API}\n", encoding="utf-8")
    (folder / "config.ini").write_text("".join(f"{key}={value}\n" for key, value in configuration(abi).items()), encoding="utf-8")
    return folder


def environment(env: dict[str, str], sdk: Path, base: Path, server: int) -> dict[str, str]:
    """What adb and the emulator run with: a home, a temporary folder and an adb server port of their own."""
    home, scratch = base / "home", base / "tmp"
    out = {name: value for name, value in env.items() if name not in DROPPED}
    own = {"HOME": home, "USERPROFILE": home, "ANDROID_USER_HOME": home / ".android", "ANDROID_EMULATOR_HOME": home / ".android",
           "ANDROID_AVD_HOME": base / "avd", "ANDROID_HOME": sdk, "ANDROID_SDK_ROOT": sdk, "TMPDIR": scratch, "TEMP": scratch,
           "TMP": scratch}
    out.update({name: str(value) for name, value in own.items()})
    out.update(ANDROID_ADB_SERVER_PORT=str(server), ADB_LOCAL_TRANSPORT_MAX_PORT="0", ADB_MDNS_AUTO_CONNECT="0")
    (home / ".android").mkdir(parents=True, exist_ok=True)
    scratch.mkdir(parents=True, exist_ok=True)
    return out


def unused(port: int) -> bool:
    with socket.socket() as held:
        try:
            held.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def console_port(free: Callable[[int], bool] = unused) -> int:
    """The first of `PORTS` with nothing on it or on the port beside it: never one another emulator holds."""
    for port in PORTS:
        if free(port) and free(port + 1):
            return port
    raise Broke(f"No free port for an emulator between {PORTS.start} and {PORTS.stop}.")


def server_port() -> int:
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        return held.getsockname()[1]


def answers(port: int) -> bool:
    with socket.socket() as asked:
        return asked.connect_ex(("127.0.0.1", port)) == 0


def end_rest(group: int) -> None:
    """Ends what the emulator started and left in its process group (its network and crash helpers)."""
    procscan.end(procscan.in_group(group))


def tail(log: Path, lines: int = 20) -> str:
    return "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]) if log.is_file() else ""


def boot(device: Running, process: subprocess.Popen, run: Callable[..., subprocess.CompletedProcess],
         pause: Callable[[float], None], clock: Callable[[], float]) -> None:
    deadline = clock() + BOOT_SECONDS
    while True:
        if process.poll() is not None:
            raise Broke(f"The emulator stopped while starting (exit {process.returncode}). Its log, {device.log}, ends:\n{tail(device.log)}")
        with contextlib.suppress(subprocess.TimeoutExpired):
            done = run(device.command("shell", "getprop", "sys.boot_completed"), env=device.env, capture_output=True, timeout=30, check=False)
            if done.returncode == 0 and done.stdout.strip() == b"1":
                return
        if clock() >= deadline:
            raise Broke(f"The emulator did not finish starting in {BOOT_SECONDS} s. Its log, {device.log}, ends:\n{tail(device.log)}")
        pause(3)


def stop(device: Running, process: subprocess.Popen, run: Callable[..., subprocess.CompletedProcess],
         end: Callable[[int], object], rest: Callable[[int], None]) -> None:
    """Stops the emulator this process started: asked by its serial while it runs (so the serial is still ours), else by its process tree."""
    if process.poll() is None:
        with contextlib.suppress(subprocess.TimeoutExpired, OSError):
            run(device.command("emu", "kill"), env=device.env, capture_output=True, timeout=30, check=False)
        try:
            process.wait(timeout=60)
        except subprocess.TimeoutExpired:
            end(process.pid)
            process.wait(timeout=30)
    rest(process.pid)


@contextlib.contextmanager
def stopped_by_signal() -> Iterator[None]:
    """SIGTERM and SIGHUP unwind as Ctrl-C does, so the emulator is stopped on the way out."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def leave(number: int, _frame: object) -> None:
        raise SystemExit(128 + number)

    numbers = [getattr(signal, name) for name in ("SIGTERM", "SIGHUP") if hasattr(signal, name)]
    before = [(number, signal.signal(number, leave)) for number in numbers]
    try:
        yield
    finally:
        for number, handler in before:
            signal.signal(number, handler)


@contextlib.contextmanager
def private_adb(adb: Path, port: int, env: dict[str, str], log: Path, *, run: Callable[..., subprocess.CompletedProcess],  # noqa: PLR0913
                start: Callable[..., subprocess.Popen], guard: object, end: Callable[[int], object], listening: Callable[[int], bool],
                pause: Callable[[float], None], clock: Callable[[], float]) -> Iterator[None]:
    """adb's server for our emulator alone, on ``port``: a child of this process, guarded like the emulator, so that it ends even when
    this process is killed. No adb command is given before it listens: one would start a server of its own, which takes USB phones."""
    serving = [str(adb), "-P", str(port)]
    with log.open("wb") as output:
        server = start([*serving, "--one-device", NO_USB, "server", "nodaemon"], env=env, stdin=subprocess.DEVNULL, stdout=output,
                       stderr=subprocess.STDOUT)
    guard.protect(server.pid)
    try:
        deadline = clock() + 60
        while not listening(port):
            if server.poll() is not None or clock() >= deadline:
                raise Broke(f"The emulator's adb server did not start. Its log, {log}, ends:\n{tail(log)}")
            pause(0.2)
        yield
    finally:
        run([*serving, "kill-server"], env=env, capture_output=True, timeout=60, check=False)
        try:
            server.wait(timeout=30)
        except subprocess.TimeoutExpired:
            end(server.pid)
        guard.release(server.pid)


@contextlib.contextmanager
def owned(home: Path, sdk: Path, *, keep_data: bool = False, camera: Path | None = None,  # noqa: PLR0913
          run: Callable[..., subprocess.CompletedProcess] = subprocess.run, start: Callable[..., subprocess.Popen] = start_process, guard: object = exit_guard, end: Callable[[int], object] = kill_process_tree,
          rest: Callable[[int], None] = end_rest, listening: Callable[[int], bool] = answers, pause: Callable[[float], None] = time.sleep,
          clock: Callable[[], float] = time.monotonic, say: Callable[[str], None] = print) -> Iterator[Running]:
    """Our own emulator, booted, for the block; stopped on the way out however the block ends. One at a time uses the virtual phone."""
    base = home / "emulator"
    base.mkdir(parents=True, exist_ok=True)
    with only_one(base / "running.lock", announce=say, note="the check's emulator is up"), stopped_by_signal():
        write_avd(base, tools.IMAGES[tools.machine()][0])
        server = server_port()
        env = environment(dict(os.environ), sdk, base, server)
        adb, emulator = program(sdk / "platform-tools" / "adb"), program(sdk / "emulator" / "emulator")
        with private_adb(adb, server, env, base / "adb.log", run=run, start=start, guard=guard, end=end, listening=listening,
                         pause=pause, clock=clock):
            port = console_port()
            log = base / "emulator.log"
            with log.open("wb") as output:
                seen = ["-camera-back", f"imagefile:{camera.resolve()}"] if camera else []
                process = start([str(emulator), f"@{AVD}", "-port", str(port), *FLAGS, *seen, *([] if keep_data else ["-wipe-data"])],
                                env=env, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT)
            guard.protect(process.pid)
            device = Running(f"emulator-{port}", adb, env, sdk, log)
            try:
                say(f"emulator: starting {device.serial}")
                boot(device, process, run, pause, clock)
                for command in PREPARE:
                    run(device.command("shell", command), env=env, capture_output=True, timeout=60, check=False)
                yield device
            finally:
                stop(device, process, run, end, rest)
                guard.release(process.pid)
                say(f"emulator: stopped {device.serial}")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python app/android/emulator.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--home", type=Path, help="the build's folder, as build.py's --home")
    parser.add_argument("--keep-data", action="store_true", help="start with what the last run left on the virtual phone")
    parser.add_argument("--camera-image", type=Path, help="a picture its back camera shows, such as a QR code to scan")
    parser.add_argument("--provision", action="store_true", help="fetch what is missing and start nothing")
    args = parser.parse_args(argv)
    env = dict(os.environ)
    try:
        home = build.folder_for(args.home, env)
        sdk = provide(home, env, provision.download_refusal)
        if args.provision:
            print(f"emulator: ready in {sdk}")
            return 0
        with owned(home, sdk, keep_data=args.keep_data, camera=args.camera_image) as device:
            print(f"emulator: {device.serial} is up. Drive it with\n  ANDROID_ADB_SERVER_PORT={device.env['ANDROID_ADB_SERVER_PORT']} "
                  f"{device.adb} -s {device.serial} shell\nCtrl-C stops it.", flush=True)
            threading.Event().wait()
    except (tools.Missing, Broke) as failure:
        print(f"emulator: {failure}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
