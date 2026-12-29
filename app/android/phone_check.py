"""Checks the Poolhouse app on Poolhouse's own Android emulator, or on a real phone named with --serial, and nothing else on either.

    python app/android/phone_check.py --out FOLDER [step ...]                                  on the emulator: the standard check
    python app/android/phone_check.py --serial SERIAL --apk app.apk --out FOLDER [step ...]    on a real phone: the last check

Steps: ``install``, ``quiet``, ``home``, ``models``, ``scan``, ``link``, ``join``, ``download``, ``chat``, ``boot``, ``swipe``, ``off``,
``crashes``. With none named: on the emulator install, quiet, home, models, scan, link, join, boot, swipe, off, crashes; on a phone install,
home, models, crashes. A step that needs the node's screens turns the node on first, on a phone only by asking its person to.
``quiet`` is the emulator's alone: it puts the app in no pool, opens it by a link and holds that nothing of the node runs or listens
until Turn on is pressed.
``scan`` and ``link`` are the emulator's alone: each links to a sample computer on this computer that answers canned data, ``scan`` by
the app reading that computer's QR code with the camera (which is shown the code), ``link`` by the same link opened from outside.
``join`` is the emulator's alone too: a real node in temporary state founds a pool (`pool_computer.py`), the app scans its join code
with the camera and joins, and each side must list the other, the computer reaching the phone.
``download`` and ``chat`` need the model on the phone. ``boot``, ``swipe`` and ``off`` are the emulator's alone too: they restart it,
swipe the app away from recents and turn the phone's node off, and hold that the node runs, or does not, as it should; ``boot`` and
``off`` found a pool on it first, and ``boot`` also force stops the app and holds that opening it is enough to run the node again. What the emulator cannot show is the table in app/android/README.md, which this
check reads: a step listed there is reported as not checkable, never as passed, and the table is printed at the end.

Without --serial the check fetches what it lacks (pinned, into the build's folder), starts an emulator of its own (`emulator.py`), runs
there and stops it, also when a step fails. It takes no phone or emulator that is already there; a phone is used only when --serial
names it.

A real phone holds a person's private data, so :class:`Phone` has no way to do more than this:

- install, open and read the log of the Poolhouse app's own debug build;
- read the screen's text, tap, type and press back only while that app is the focused window;
- take a screenshot only while it is focused and nothing of the system (lock screen, notification, shade) is drawn over it, checked
  before and after, with the status bar cut off.

It never wakes or unlocks a phone and changes no setting: where a person has to unlock, allow or tap, it says so once and waits. Only
:class:`OwnEmulator`, the one this check started, is woken and has Android's questions answered.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import os
import re
import shlex
import shutil
import struct
import subprocess
import sys
import time
import urllib.parse
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PACKAGE = "app.poolhouse.phone"
#: The process of the phone's node (`NodeService`), apart from the app's screens, and the port it listens on for its pool.
NODE_PROCESS = f"{PACKAGE}:node"
NODE_PORT = 7447
ACTIVITY = f"{PACKAGE}/.MainActivity"
#: The APK `build.py` writes, installed when --apk names none.
BUILT_APK = ROOT / "app" / "src-tauri" / "gen" / "android" / "app" / "build" / "outputs" / "apk" / "universal" / "debug" / "app-universal-debug.apk"
#: The one place what the emulator cannot show is written.
README = HERE / "README.md"
LIMITS = ("<!-- emulator-cannot -->", "<!-- /emulator-cannot -->")
#: The share of the screen's height cut from the top of a real phone's screenshot: its status bar shows other apps' notification
#: icons. The cut takes some of the app's own top row with it, so the check's own emulator, with nothing private on it, is not cut.
STATUS_BAR = 0.06
#: Seconds the app may be out of front, as while a screen opens, before the person is asked to bring it back.
GRACE = 15
QUESTION = "What is 17 times 23? Answer with the number only."
ANSWER = "391"
MODEL = "Gemma 4 E2B"
#: How every model's title begins: a model's own button lies between its title and the next one.
MODELS = "Gemma 4 "
#: Android's own window that asks for a permission, and its buttons that allow, in the order they are preferred.
PERMISSIONS = "com.google.android.permissioncontroller"
ALLOWS = ("While using the app", "Allow")
#: The words of the app's two bars, which stay where they are; anything else may have to be scrolled to between them.
BARS = ("Chat", "Jobs", "Pool", "Studio", "Settings", "Devices", "Models", "What fits")
#: The share of the screen's height between the bars: what lies outside it may be under one of them.
CLEAR = (0.1, 0.87)
#: The app's bottom bar, top to bottom of each place, and words each shows on a phone with no computer linked.
TABS = (("Chat", ""), ("Jobs", ""), ("Pool", "Link a computer"), ("Studio", ""), ("Settings", ""))
STEPS = ("install", "quiet", "home", "models", "scan", "link", "join", "download", "chat", "boot", "swipe", "off", "crashes")
PHONE_STEPS = ("install", "home", "models", "crashes")
EMULATOR_STEPS = ("install", "quiet", "home", "models", "scan", "link", "join", "boot", "swipe", "off", "crashes")
#: A link as another app or a web page may hand one to Poolhouse; nothing answers at it.
QUIET_LINK = "poolhouse://link?v=1&at=10.0.2.2%3A9&code=quiet"
#: Seconds a restarted emulator has to finish starting.
BOOT_PATIENCE = 420
#: CPU permits held while the emulator runs: as many as it is given processors.
PERMITS = 4
#: Seconds a screen is waited for on the check's own emulator: nobody there has to unlock or tap anything.
OWN_PATIENCE = 180


class Failed(Exception):
    """A check that did not hold."""


@dataclass(frozen=True)
class Node:
    text: str
    description: str
    left: int
    top: int
    right: int
    bottom: int

    @property
    def centre(self) -> tuple[int, int]:
        return (self.left + self.right) // 2, (self.top + self.bottom) // 2

    @property
    def words(self) -> str:
        return self.text or self.description


@dataclass(frozen=True)
class Sample:
    """The sample computer's offer: its `poolhouse://link` address, and a picture of the same link as a QR code."""

    link: str
    picture: Path


@dataclass(frozen=True)
class Limit:
    """One row of the README's table of what the emulator cannot show."""

    name: str
    steps: tuple[str, ...]
    why: str
    real: str


def limits(readme: Path = README) -> list[Limit]:
    text = readme.read_text(encoding="utf-8")
    start, end = LIMITS
    if start not in text or end not in text:
        raise Failed(f"{readme} has no table between {start} and {end}.")
    rows = [[cell.strip() for cell in line.strip().strip("|").split("|")]
            for line in text.split(start, 1)[1].split(end, 1)[0].splitlines() if line.strip().startswith("|")]
    return [Limit(name, tuple(step for step in re.findall(r"[a-z]+", steps) if step in STEPS), why, real)
            for name, steps, why, real in rows[2:]]


def focused_package(window: str) -> str:
    """The package of the focused window in ``dumpsys window``; empty for a system window such as the lock screen or the shade."""
    found = re.search(r"mCurrentFocus=Window\{\S+ \S+ ([\w.]+)/", window)
    return found.group(1) if found else ""


def covered(window: str) -> bool:
    """Whether the system may be drawing over the app: locked, the shade or a heads-up notification shown, or not known."""
    if "isKeyguardShowing=true" in window or "mDreamingLockscreen=true" in window:
        return True
    shade = re.search(r"Window\{\S+ \S+ NotificationShade\}:(.*?)(?=\n\s*Window #|\Z)", window, re.S)
    return shade is None or "isVisible=false" not in shade.group(1)


def png(width: int, height: int, rgba: bytes) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\0" + rgba[row * width * 4:(row + 1) * width * 4] for row in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b"")


def screen_png(raw: bytes, top_cut: float) -> bytes:
    """``screencap``'s raw picture as a PNG with ``top_cut`` of its height left off the top."""
    if len(raw) < 16:
        raise Failed("The phone gave no picture.")
    width, height = struct.unpack_from("<II", raw)
    size = width * height * 4
    # The header is 12 bytes before Android 9 and 16 since; the pixels are the rest.
    pixels = raw[len(raw) - size:]
    if width <= 0 or height <= 0 or len(raw) - size not in (12, 16):
        raise Failed("The phone's picture is not in the expected form.")
    cut = int(height * top_cut)
    return png(width, height - cut, pixels[cut * width * 4:])


class Phone:
    top_cut = STATUS_BAR

    def __init__(self, serial: str, adb: Path, run: Callable[..., subprocess.CompletedProcess] = subprocess.run):
        if not serial:
            raise Failed("Name the phone with --serial.")
        self.serial, self.adb, self.run = serial, adb, run

    def _adb(self, *args: str, timeout: float = 60) -> bytes:
        done = self.run([str(self.adb), "-s", self.serial, *args], capture_output=True, timeout=timeout, check=False)
        if done.returncode != 0:
            raise Failed(f"adb {args[0]} failed: {done.stderr.decode(errors='replace').strip()[:300]}")
        return done.stdout

    def _shell(self, command: str) -> str:
        return self._adb("shell", command).decode(errors="replace")

    def packages(self) -> list[str]:
        """The installed packages whose name begins like the app's; no other package is listed."""
        listed = self._shell("pm list packages --user 0 app.poolhouse")
        return sorted(line.removeprefix("package:").strip() for line in listed.splitlines() if line.startswith("package:app.poolhouse"))

    def install(self, apk: Path) -> None:
        self._adb("install", "-r", str(apk), timeout=600)

    def launch(self) -> None:
        self._shell(f"am start -n {ACTIVITY}")

    def _window(self) -> str:
        return self._shell("dumpsys window")

    def in_front(self) -> bool:
        window = self._window()
        return focused_package(window) == PACKAGE and "isKeyguardShowing=true" not in window

    def uncovered(self) -> bool:
        window = self._window()
        return focused_package(window) == PACKAGE and not covered(window)

    def _dump(self, package: str) -> list[Node]:
        """The text `package` shows, from the screen's own description of itself."""
        said = self._adb("exec-out", "uiautomator", "dump", "/dev/tty").decode(errors="replace")
        start, end = said.find("<?xml"), said.rfind("</hierarchy>")
        if start < 0 or end < 0:
            return []
        found = []
        text = said[start:end + len("</hierarchy>")]
        if "<!" in text:  # a screen dump has no document type or entity; one that does is not read
            return []
        for element in ElementTree.fromstring(text).iter("node"):  # noqa: S314 - no entity can be in it, checked above
            if element.get("package") != package:
                continue
            left, top, right, bottom = map(int, re.findall(r"-?\d+", element.get("bounds", "[0,0][0,0]")))
            # An empty field of the app's page gives its label only as `hint`.
            found.append(Node(element.get("text", ""), element.get("content-desc", "") or element.get("hint", ""), left, top, right, bottom))
        return found

    def nodes(self) -> list[Node] | None:
        """The app's own text on the screen: None when it is not in front, empty when it is but cannot be read just now."""
        return self._dump(PACKAGE) if self.in_front() else None

    def tap(self, node: Node) -> bool:
        if not self.uncovered():
            return False
        x, y = node.centre
        self._shell(f"input tap {x} {y}")
        return True

    def back(self) -> bool:
        if not self.uncovered():
            return False
        self._shell("input keyevent KEYCODE_BACK")
        return True

    def type_text(self, text: str) -> bool:
        if not self.uncovered():
            return False
        self._shell(f"input text {shlex.quote(text.replace(' ', '%s'))}")
        return True

    def screenshot(self, path: Path) -> bool:
        if not self.uncovered():
            return False
        raw = self._adb("exec-out", "screencap")
        if not self.uncovered():
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(screen_png(raw, self.top_cut))
        return True

    def _pidof(self, names: str) -> list[str]:
        done = self.run([str(self.adb), "-s", self.serial, "shell", f"pidof {names}"], capture_output=True, timeout=60, check=False)
        return done.stdout.decode().split() if done.returncode == 0 else []

    def pids(self) -> list[str]:
        """The app's processes: its screens' and its node's."""
        return self._pidof(f"{PACKAGE} {NODE_PROCESS}")

    def log(self, pid: str) -> str:
        if not pid.isdigit():
            raise Failed("No process of the app to read the log of.")
        return self._adb("logcat", "-d", f"--pid={pid}").decode(errors="replace")


class OwnEmulator(Phone):
    """The emulator this check started: nobody's phone, so it may be woken, its questions answered and any of it photographed."""

    top_cut = 0.0

    def question(self) -> list[Node]:
        """What Android's permission window shows, empty when it is not asking."""
        return self._dump(PERMISSIONS) if focused_package(self._window()) == PERMISSIONS else []

    def allow(self) -> bool:
        asked = self.question()
        for words in ALLOWS:
            if button := next((node for node in asked if node.words == words), None):
                x, y = button.centre
                self._shell(f"input tap {x} {y}")
                return True
        return False

    def recover(self) -> None:
        """Brings the app back in front: awake, unlocked, Android's question allowed, the app opened."""
        if not self.allow():
            self._shell("input keyevent KEYCODE_WAKEUP")
            self._shell("wm dismiss-keyguard")
            self.launch()

    def snapshot(self, path: Path) -> None:
        """The whole screen as it is, the app or not: there is nothing private on this one."""
        raw = self._adb("exec-out", "screencap")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(screen_png(raw, self.top_cut))

    def open_link(self, link: str) -> None:
        self._shell(f"am start -a android.intent.action.VIEW -d {shlex.quote(link)} {PACKAGE}")

    def force_stop(self) -> None:
        """Ends everything of the app, its node too, as Settings' Force stop does."""
        self._shell(f"am force-stop {PACKAGE}")

    def forget_pool(self) -> None:
        """Stops the app and removes its node's membership and switch: a phone in no pool again, with the models it had."""
        self.force_stop()
        self._shell(f"run-as {PACKAGE} rm -rf files/home/.poolhouse/node files/home/.poolhouse/node-off")

    def size(self) -> tuple[int, int]:
        width, height = (int(side) for side in re.findall(r"(\d+)x(\d+)", self._shell("wm size"))[-1])
        return width, height

    def clear(self, node: Node) -> bool:
        """Whether ``node`` is shown between the app's bars. The page says nothing of the bounds of what is far off the screen, and
        flattens what has scrolled above it."""
        height = self.size()[1]
        return node.bottom - node.top > 1 and height * CLEAR[0] < node.centre[1] < height * CLEAR[1]

    def scroll_to(self, node: Node) -> None:
        """Moves the page a quarter of the screen toward ``node``."""
        width, height = self.size()
        above = (node.right, node.bottom) != (0, 0) and node.centre[1] < height // 2
        start, end = (height * 4 // 10, height * 65 // 100) if above else (height * 65 // 100, height * 4 // 10)
        self._shell(f"input swipe {width // 2} {start} {width // 2} {end} 500")

    def hide_keyboard(self) -> None:
        self._shell("input keyevent KEYCODE_ESCAPE")

    def node_pid(self) -> str:
        return next(iter(self._pidof(NODE_PROCESS)), "")

    def listening(self, port: int) -> bool:
        rows = (line.split() for line in self._shell("cat /proc/net/tcp /proc/net/tcp6").splitlines())
        return any(len(row) > 3 and row[1].endswith(f":{port:04X}") and row[3] == "0A" for row in rows)

    def opened(self) -> bool:
        """Whether a screen of the app exists."""
        return f"{PACKAGE}/" in self._shell("dumpsys activity activities")

    def in_recents(self) -> bool:
        return bool(re.search(rf"Recent #\d+: .*\b{re.escape(PACKAGE)}\b", self._shell("dumpsys activity recents")))

    def swipe_away(self, pause: Callable[[float], None]) -> None:
        """Opens recents from the home screen and flings the app's picture, the one in the middle, off the top."""
        width, height = self.size()
        for key in ("KEYCODE_HOME", "KEYCODE_APP_SWITCH"):
            self._shell(f"input keyevent {key}")
            pause(2)
        # A slower swipe than this moves nothing on the emulator's launcher.
        self._shell(f"input swipe {width // 2} {height * 6 // 10} {width // 2} {height // 50} 80")

    def node_service(self) -> bool:
        """Whether the node's service runs. Its process can be there without it: Android keeps the one that asked, after a restart,
        whether to start the node."""
        return "NodeService" in self._shell(f"dumpsys activity services {PACKAGE}")

    def node_log(self) -> str:
        return self._adb("logcat", "-d", "-s", "PoolhouseNode").decode(errors="replace")

    def boot_id(self) -> str:
        """This start of the emulator's, or empty while it cannot say it has finished starting."""
        done = self.run([str(self.adb), "-s", self.serial, "shell", "getprop sys.boot_completed; cat /proc/sys/kernel/random/boot_id"],
                        capture_output=True, timeout=60, check=False)
        said = done.stdout.decode().split()
        return said[1] if done.returncode == 0 and len(said) == 2 and said[0] == "1" else ""

    def reboot(self) -> None:
        self._adb("reboot")


def pick(nodes: list[Node], words: str) -> Node | None:
    """The node saying exactly ``words`` (the lowest one: a tab sits under a title of the same name), else one containing them."""
    exact = [n for n in nodes if n.words == words]
    return max(exact, key=lambda n: n.top) if exact else next((n for n in nodes if words in n.words), None)


def printed(line: str) -> None:
    """A line of the report, shown as it happens even where the output is piped."""
    print(line, flush=True)


class Check:
    def __init__(self, phone: Phone, apk: Path, out: Path, patience: float = 900, pause: Callable[[float], None] = time.sleep,  # noqa: PLR0913
                 clock: Callable[[], float] = time.monotonic, say: Callable[[str], None] | None = None,  # the clock and the voice are injected
                 blocked: dict[str, str] | None = None, sample: Sample | None = None, computer: object = None,
                 camera: Path | None = None):
        self.phone, self.apk, self.out, self.patience = phone, apk, out, patience
        self.pause, self.clock, self.say = pause, clock, say or printed
        self.own = phone if isinstance(phone, OwnEmulator) else None
        self.blocked, self.sample, self.computer, self.camera = blocked or {}, sample, computer, camera
        self.passed: list[str] = []
        self.failed: list[str] = []
        self.unchecked: list[str] = []
        self.pids: set[str] = set()
        self.away: float | None = None
        self.told = False

    def report(self, line: str) -> None:
        self.say(line)
        self.out.mkdir(parents=True, exist_ok=True)
        with (self.out / "report.txt").open("a", encoding="utf-8") as file:
            file.write(line + "\n")

    def wait(self, what: str, found: Callable[[list[Node]], Node | bool | None], patience: float | None = None) -> Node | bool:
        """Reads the app's screen until ``found`` answers. While the app is away, a person is told once to bring it back; our own
        emulator brings it back itself."""
        deadline = self.clock() + (self.patience if patience is None else patience)
        while True:
            self.pids.update(self.phone.pids())
            nodes = self.phone.nodes()
            if nodes is None:
                self.away = self.clock() if self.away is None else self.away
                if not self.told and self.clock() - self.away >= GRACE:
                    if self.own:
                        self.own.recover()
                        self.away = None
                    else:
                        self.report("WAITING: unlock the phone and open Poolhouse (answer anything it asks).")
                        self.told = True
            else:
                self.away, self.told = None, False
                answer = found(nodes)
                if answer:
                    return answer
            if self.clock() >= deadline:
                raise Failed(f"Not seen in time: {what}")
            self.pause(2)

    def until(self, what: str, found: Callable[[], object], patience: float | None = None) -> object:
        """Asks ``found`` until it answers, whatever is on the screen."""
        deadline = self.clock() + (self.patience if patience is None else patience)
        while not (answer := found()):
            if self.clock() >= deadline:
                raise Failed(f"Not seen in time: {what}")
            self.pause(2)
        return answer

    def see(self, words: str, patience: float | None = None) -> Node:
        return self.wait(words, lambda nodes: pick(nodes, words), patience)

    def press(self, words: str) -> None:
        for _ in range(12):
            node = self.see(words)
            if self.own and words not in BARS and not self.own.clear(node):
                self.own.scroll_to(node)
            elif self.phone.tap(node):
                return
            self.pause(2)
        raise Failed(f"Something stays over the app, or it cannot be scrolled to; not tapped: {words}")

    def picture(self, name: str) -> None:
        if self.phone.screenshot(self.out / f"{name}.png"):
            self.report(f"picture: {name}.png")
        else:
            self.report(f"picture skipped ({name}): the app was not alone on the screen")

    def asked(self, what: str, name: str, patience: float = 10) -> bool:
        """Android's question about `what`, when it asks: on our emulator it is photographed and allowed; a person is told to."""
        if not self.own:
            self.report(f"ON THE PHONE: if Android asks about {what}, allow it.")
            return False
        deadline = self.clock() + patience
        while not (question := self.own.question()):
            if self.clock() >= deadline:
                return False
            self.pause(1)
        self.own.snapshot(self.out / f"{name}.png")
        self.report(f"Android asked about {what}: \"{next((n.words for n in question if n.words), '')}\" ({name}.png)")
        if not self.own.allow():
            raise Failed(f"Android asked about {what} with no button this check knows.")
        return True

    def start(self) -> None:
        self.phone.launch()
        self.wait("the app", lambda nodes: nodes or None)

    def node_on(self) -> None:
        """The app open with its node on, which is when it has its five places. A phone in no pool starts none until Turn on is
        pressed, which this check does only on its own emulator."""
        self.start()
        place = TABS[1][0]
        shown = self.wait("the app's places, or the button that turns the node on",
                          lambda nodes: next((n for words in (place, "Turn on") for n in nodes if n.words == words), None))
        if shown.words == place:
            return
        if self.own:
            self.press("Turn on")
        else:
            self.report("ON THE PHONE: its node is off. Tap the button that turns it on; this check does not.")
        self.see(place)

    def tab(self, name: str) -> None:
        """A place of the app, by its button in the bottom bar."""
        self.press(name)
        self.pause(1)

    # The steps.

    def install(self) -> None:
        before = self.phone.packages()
        self.phone.install(self.apk)
        after = self.phone.packages()
        if PACKAGE not in after:
            raise Failed("The app is not installed after installing it.")
        others = [name for name in after if name != PACKAGE]
        self.report(f"installed {PACKAGE}; before: {before or 'none'}; other Poolhouse packages: {others or 'none'}")
        if others:
            raise Failed(f"The phone has more than the one app: {others}")

    def quiet(self) -> None:
        """A phone in no pool runs nothing of the node, however the app is opened, until its person turns it on."""
        self.mine().forget_pool()
        self.mine().open_link(QUIET_LINK)
        self.wait("the app", lambda nodes: nodes or None)
        self.pause(15)  # the node and its daemon are up well within this where they are started
        if self.mine().node_service() or self.mine().listening(NODE_PORT):
            raise Failed("The node runs on a phone in no pool that nobody turned on: opening a link started it.")
        self.see("Turn on")
        self.picture("00-quiet")
        self.report("opened by a link, in no pool: nothing of the node runs or listens")
        self.press("Turn on")
        self.until("the node", self.serving)
        self.report("turned on: the node runs and listens")

    def check_home(self) -> None:
        """The five places of the app, each opened from the bottom bar and photographed."""
        self.node_on()
        for number, (name, shows) in enumerate(TABS, start=1):
            self.tab(name)
            if shows:
                self.see(shows)
            self.picture(f"{number:02d}-{name.lower()}")
        self.tab(TABS[0][0])

    def models(self) -> None:
        self.node_on()
        self.tab("Pool")
        self.press("Models")
        self.see("Models on this phone")
        self.see(MODEL)
        self.picture("06-models")

    def sampled(self) -> Sample:
        if not self.own or not self.sample:
            raise Failed("This links to a sample computer beside the emulator; on a phone, link it to your computer by hand.")
        return self.sample

    def words(self) -> None:
        """Waits for the words to compare, answering Android's question about the local network on the way."""
        deadline = self.clock() + 90
        while True:
            if self.own.question():
                self.asked("reaching devices on the network", "09-network-question")
                self.press("Link")  # the first try stopped at the question; the address is still in its field
            shown = self.phone.nodes() or []
            if pick(shown, "Check the words"):
                return
            if self.clock() >= deadline:
                said = next((n.words for n in shown if "may not" in n.words or "Error" in n.words), "")
                raise Failed(f"The words to compare were not shown. {said}".strip())
            self.pause(2)

    def agree(self, name: str) -> None:
        """The words agreed, the computer linked, then removed again."""
        self.picture(f"{name}-words")
        self.press("They match")
        self.see("Linked computer", patience=90)
        self.picture(f"{name}-linked")
        self.press("Unlink")
        self.see("Link a computer", patience=90)
        self.report("linked to the sample computer (canned data) over its pinned certificate, then unlinked")

    def scan(self) -> None:
        """Linking by the join code: the app reads the sample computer's QR code with the camera, which is shown it."""
        self.shown(self.sampled().picture)
        self.node_on()
        self.tab("Pool")
        self.press("Devices")
        self.press("Scan the code")
        self.asked("the camera", "07-camera-question")
        self.words()
        self.report("the app read the join code from its camera")
        self.agree("10-scan")

    def link(self) -> None:
        """Linking by a `poolhouse://link` address opened from outside the app, as a tapped one does."""
        sample = self.sampled()
        self.node_on()
        self.own.open_link(sample.link)
        # An opened link reloads the page on Pool. Wait for the address it fills in: the page from before may show the same card.
        self.see(urllib.parse.parse_qs(urllib.parse.urlsplit(sample.link).query)["at"][0])
        self.press("Link")
        self.words()
        self.agree("11-link")

    def shown(self, picture: Path) -> None:
        """What the emulator's camera sees from now on."""
        if self.camera:
            shutil.copyfile(picture, self.camera)

    def join(self) -> None:
        """Joining a computer's pool: a real node of its own founds one, the app scans its join code and joins, and each side lists
        the other, the computer reaching the phone."""
        if not self.own or not self.computer:
            raise Failed("This joins the pool of a computer made beside the emulator; on a phone, join your computer's by hand.")
        computer = self.computer
        self.mine().forget_pool()
        self.node_on()
        self.tab("Pool")
        self.press("Join another pool")
        address = computer.invite()
        self.shown(computer.picture)
        self.press("Scan a code")
        self.asked("the camera", "14-join-camera-question")
        self.see(address, patience=90)
        self.report("the app read the computer's join code from its camera")
        self.picture("15-join-scanned")
        self.press("Join that pool")
        self.until("the computer to list the phone as a member", computer.members, patience=90)
        self.report("the computer lists the phone as a member")
        # Behind the emulator's NAT the computer cannot dial the phone, so it is reached over the connection the phone keeps to it.
        try:
            member = self.until("the computer to reach the phone",
                                lambda: next((m for m in computer.members() if m["connected"] and m["reach"] in ("direct", "channel")), None),
                                patience=120)
        except Failed as failure:
            raise Failed(f"{failure}; the computer's node says {computer.members()}") from failure
        self.report(f"the computer reaches the phone ({member['name']}): {member['reach']}")
        self.wait("the computer on the phone's Pool screen", lambda nodes: pick(nodes, computer.own_name()), patience=90)
        self.report("the phone lists the computer in its pool")
        self.picture("17-joined")

    def button_under(self, title: str, labels: tuple[str, ...]) -> Callable[[list[Node]], Node | None]:
        def found(nodes: list[Node]) -> Node | None:
            top = next((n.top for n in nodes if n.words == title or n.words.startswith(title)), None)
            if top is None:
                return None
            end = min((n.top for n in nodes if n.top > top and n.words.startswith(MODELS)), default=float("inf"))
            below = sorted((n for n in nodes if top < n.top < end and n.words.startswith(labels)), key=lambda n: n.top)
            return below[0] if below else None
        return found

    def ready(self, nodes: list[Node]) -> Node | None:
        """The model's title once it is in use, else its Use button."""
        return next((n for n in nodes if n.words.startswith(MODEL) and "in use" in n.words), None) or self.button_under(MODEL, ("Use",))(nodes)

    def download(self) -> None:
        self.models()
        button = self.wait("the model's button",
                           lambda nodes: self.ready(nodes) or self.button_under(MODEL, ("Download ", "Continue download"))(nodes))
        if button.words.startswith(("Download ", "Continue download")):
            if not self.phone.tap(button):
                raise Failed("The download button could not be tapped.")
            self.asked("notifications", "12-notification-question", patience=5)
            button = self.wait("the finished download", self.ready, patience=3600)
        if button.words == "Use":
            self.phone.tap(button)
        self.picture("12-downloaded")

    def chat(self) -> None:
        self.node_on()
        self.tab("Chat")
        self.see(f"Chat with {MODEL}")
        self.press("Message")
        if not self.phone.type_text(QUESTION):
            raise Failed("The question could not be typed.")
        self.press("Send")
        started = self.clock()
        # The line counting the context's tokens can hold any number, so it is not an answer.
        self.wait("the model's answer", lambda nodes: any(ANSWER in n.words and "tokens" not in n.words for n in nodes), patience=600)
        self.report(f"the model on the phone answered {ANSWER} within {self.clock() - started:.0f} s")
        self.picture("13-chat")

    def mine(self) -> OwnEmulator:
        if not self.own:
            raise Failed("This restarts the phone or stops its node: it is done only on the check's own emulator.")
        return self.own

    def serving(self) -> str:
        """The node's process once it listens for its pool, else empty."""
        pid = self.mine().node_pid()
        return pid if pid and self.mine().listening(NODE_PORT) else ""

    def pooled(self) -> None:
        """A pool on the phone, founded from its own Pool screen when it is in none."""
        self.node_on()
        self.tab("Pool")
        self.see("Add a device")
        if not pick(self.phone.nodes() or [], "Found a new pool"):
            return
        self.press("Found a new pool")
        self.press("Pool name")
        if not self.phone.type_text("check"):
            raise Failed("The pool's name could not be typed.")
        self.mine().hide_keyboard()
        self.press("Found this pool")
        self.wait("the founded pool", lambda nodes: pick(nodes, "Add a device") and not pick(nodes, "Found a new pool"))
        self.report("founded a pool on the phone")

    def restart(self) -> None:
        if self.pids:
            self.crashes()  # the log does not outlive the restart
        before = self.mine().boot_id()
        self.mine().reboot()
        self.until("the emulator to start again", lambda: self.mine().boot_id() not in ("", before), patience=BOOT_PATIENCE)
        self.pids.clear()

    def boot(self) -> None:
        """The phone, in a pool, is its node again after a restart, with nobody opening the app."""
        self.mine()
        self.pooled()
        self.restart()
        self.until("the node after the restart", self.serving)
        if self.mine().opened():
            raise Failed("A screen of the app is open, so the restart says nothing about the node alone.")
        self.report("restarted: the node runs and listens, with the app never opened")
        self.mine().force_stop()
        self.until("the node to stop", lambda: not self.mine().node_service() and not self.mine().listening(NODE_PORT))
        self.start()
        self.until("the node after the app was opened", self.serving)
        self.report("force stopped and opened: in a pool, the node runs again with nothing pressed")

    def swipe(self) -> None:
        """Swiping the app away from recents leaves its node running."""
        self.mine()
        self.node_on()
        pid = self.until("the node", self.serving)
        for _ in range(3):  # recents' first showing explains itself and swallows a swipe
            self.mine().swipe_away(self.pause)
            self.pause(3)
            if not self.mine().in_recents():
                break
        if self.mine().in_recents():
            raise Failed("The app is still among the recent apps.")
        self.pause(10)
        if self.serving() != pid:
            raise Failed("Swiping the app away stopped the node.")
        self.report("swiped away from recents (no task of the app is left): the node still runs and listens")

    def off(self) -> None:
        """The switch on Pool turns the node off, off stays off across a restart, and on brings it back."""
        self.mine()
        self.pooled()
        self.press("Turn off")
        self.see("Turn on", patience=90)
        self.until("the node to stop", lambda: not self.mine().node_service() and not self.mine().listening(NODE_PORT))
        self.picture("14-node-off")
        self.restart()
        self.until("the phone to say it left the node off", lambda: "node is off" in self.mine().node_log(), patience=BOOT_PATIENCE)
        if self.mine().node_service() or self.mine().listening(NODE_PORT):
            raise Failed("The node runs after a restart although it was turned off.")
        self.report("turned off and restarted: nothing of the node runs or listens")
        self.start()
        self.press("Turn on")
        self.until("the node", self.serving)
        self.report("turned on again: the node runs and listens")

    def crashes(self) -> None:
        self.pids.update(self.phone.pids())
        if not self.pids:
            raise Failed("The app was never seen running.")
        self.out.mkdir(parents=True, exist_ok=True)
        for pid in sorted(self.pids):
            log = self.phone.log(pid)
            (self.out / f"log-{pid}.txt").write_text(log, encoding="utf-8")
            if "FATAL EXCEPTION" in log or "Fatal signal" in log:
                raise Failed(f"The app crashed (see log-{pid}.txt).")
        self.report(f"no crash in the app's log ({len(self.pids)} process(es))")

    def left_behind(self, step: str) -> None:
        """The screen as a failed step left it: only on our own emulator, where nothing is private."""
        if self.own:
            with contextlib.suppress(Failed, subprocess.TimeoutExpired):
                self.own.snapshot(self.out / f"{step}-failed.png")
                self.report(f"picture: {step}-failed.png")

    def run(self, steps: list[str]) -> bool:
        for step in steps:
            if why := self.blocked.get(step):
                self.report(f"NOT CHECKABLE HERE {step}: {why}")
                self.unchecked.append(step)
                continue
            action = self.check_home if step == "home" else getattr(self, step)
            try:
                action()
                self.report(f"PASS {step}")
                self.passed.append(step)
            except Failed as failure:
                self.report(f"FAIL {step}: {failure}")
                self.failed.append(step)
                self.left_behind(step)
                if step == "install":
                    break
        return not self.failed


def emulator_report(check: Check, rows: list[Limit]) -> None:
    """The end of an emulator run: what was checked, what was not, and the whole list of what only a real phone shows."""
    check.report(f"emulator: passed {', '.join(check.passed) or 'nothing'}; failed {', '.join(check.failed) or 'nothing'}; "
                 f"not checkable here {', '.join(check.unchecked) or 'none of the steps asked'}")
    check.report("Only a real phone shows these (app/android/README.md):")
    for row in rows:
        check.report(f"  {row.name}: {row.why} On a phone: {row.real}")


def apk_package(apk: Path, sdk: Path, run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> str:
    tools = sorted((sdk / "build-tools").glob("*/aapt2*"))
    if not tools:
        raise Failed(f"No aapt2 under {sdk / 'build-tools'}.")
    done = run([str(tools[-1]), "dump", "packagename", str(apk)], capture_output=True, timeout=120, check=False)
    return done.stdout.decode().strip()


def ours(apk: Path, sdk: Path) -> Path:
    found = apk_package(apk, sdk)
    if found != PACKAGE:
        raise Failed(f"{apk} is {found or 'not a readable APK'}, not {PACKAGE}: nothing was installed.")
    return apk


def android() -> None:
    """Makes the build's modules and Poolhouse's importable: this file is run as a script."""
    sys.path[:0] = [str(HERE), str(ROOT / "scripts"), str(ROOT / "src")]


def find_sdk(asked: Path | None) -> Path:
    """The SDK `asked` names, else one of this computer's that holds `aapt2` and `adb`, else the build's own: its `platform-tools`
    and `build-tools` are fetched into the build's folder the first time (`android_tools.py`)."""
    if asked:
        return asked
    android()
    import android_tools as tools
    import build

    from poolhouse import provision

    names = ("build-tools", "platform-tools")
    try:
        return tools.find_sdk(build.sdk_candidates(dict(os.environ), Path.home()), names)
    except tools.Missing:
        try:
            return tools.provide_sdk(build.default_home(dict(os.environ), Path.home()) / "sdk", names, provision.download_refusal)
        except tools.Missing as missing:
            raise Failed(str(missing)) from missing


@contextlib.contextmanager
def sample_computer(classpath: Path, java: Path, out: Path, start: Callable[..., subprocess.Popen],
                    end: Callable[[int], object]) -> Iterator[Sample]:
    """The sample computer of the app's own checks (core, `SampleDay.kt`) on this computer's loopback, which an emulator reaches at
    10.0.2.2, while the block runs."""
    out.mkdir(parents=True, exist_ok=True)
    log, picture = out / "sample-computer.log", out / "join-code.png"
    with log.open("wb") as output:
        process = start([str(java / "bin" / "java"), "-cp", classpath.read_text(encoding="utf-8").strip(), "app.poolhouse.core.SampleDayKt",
                         "0", str(picture)], stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 120
        while "sample computer ready" not in (said := log.read_text(encoding="utf-8", errors="replace")):
            if process.poll() is not None or time.monotonic() >= deadline:
                raise Failed(f"The sample computer did not start: {said.strip()[-300:]}")
            time.sleep(1)
        offer = re.search(r"^link for 10\.0\.2\.2: (poolhouse://link\S+)$", said, re.M)
        if not offer or not picture.is_file():
            raise Failed("The sample computer offered no link, or no picture of it.")
        yield Sample(offer.group(1), picture)
    finally:
        end(process.pid)


def sample_for(home: Path, out: Path) -> Callable[[], contextlib.AbstractContextManager[Sample]]:
    """Builds the sample computer's classpath (before any CPU permit is held: the build takes its own) and says how to start it."""
    import build

    from poolhouse import provision
    from poolhouse.platform import start_process
    from poolhouse.serve.process import kill_process_tree

    if build.main(["sample", "--home", str(home)]) != 0:
        raise Failed("The sample computer could not be built.")
    java = build.provided(lambda: build.find_java(dict(os.environ)),
                          lambda: build.tools.provide_java(home / "jdk", provision.download_refusal), f"a JDK {build.JDK_MIN}")
    classpath = HERE / "core" / "build" / "sample-classpath.txt"
    return functools.partial(sample_computer, classpath, java, out, start_process, kill_process_tree)


def on_phone(args: argparse.Namespace, steps: list[str]) -> bool:
    sdk = find_sdk(args.sdk)
    apk = ours(args.apk, sdk)
    adb = sdk / "platform-tools" / ("adb.exe" if sys.platform == "win32" else "adb")
    return Check(Phone(args.serial, adb), apk, args.out).run(steps)


def on_emulator(args: argparse.Namespace, steps: list[str]) -> bool:
    android()
    import build
    import emulator
    import pool_computer
    import testslots

    from poolhouse import provision

    rows = limits()
    blocked = {step: row.name for row in rows for step in row.steps}
    env = dict(os.environ)
    try:
        home = build.folder_for(args.home, env)
        sdk = emulator.provide(home, env, provision.download_refusal)
        apk = ours(args.apk, sdk)
        linking = {"scan", "link"} & set(steps)
        sampling = sample_for(home, args.out) if linking else contextlib.nullcontext
        joining = functools.partial(pool_computer.pooled, args.out) if "join" in steps else contextlib.nullcontext
        with testslots.lease(PERMITS, 1, label="Android emulator check"), sampling() as sample, joining() as computer:
            first = sample or computer
            camera = args.out / "camera.png" if first else None
            if first:
                args.out.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(first.picture, camera)
            with emulator.owned(home, sdk, keep_data=args.keep_data, camera=camera) as device:
                phone = OwnEmulator(device.serial, device.adb, functools.partial(subprocess.run, env=device.env))
                check = Check(phone, apk, args.out, patience=OWN_PATIENCE, blocked=blocked, sample=sample, computer=computer,
                              camera=camera)
                check.report(f"on the check's own emulator, {device.serial}")
                ok = check.run(steps)
                emulator_report(check, rows)
                return ok
    except (build.Missing, emulator.Broke) as failure:
        raise Failed(str(failure)) from failure


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("steps", nargs="*", help=f"of {', '.join(STEPS)}")
    parser.add_argument("--serial", help="a real phone, as `adb devices` names it; with none, the check's own emulator is started")
    parser.add_argument("--apk", type=Path, default=BUILT_APK, help="the APK to check (default: the one build.py wrote)")
    parser.add_argument("--out", type=Path, required=True, help="where the report, pictures and the app's log go")
    parser.add_argument("--sdk", type=Path, help="with --serial: an Android SDK with build-tools and platform-tools "
                                                 "(default: this computer's, else the build's own)")
    parser.add_argument("--home", type=Path, help="the build's folder, as build.py's --home")
    parser.add_argument("--keep-data", action="store_true", help="the emulator starts with what the last run left (a downloaded model)")
    args = parser.parse_args(argv)
    unknown = [step for step in args.steps if step not in STEPS]
    if unknown:
        parser.error(f"no step {', '.join(unknown)}; the steps are {', '.join(STEPS)}")
    steps = args.steps or list(PHONE_STEPS if args.serial else EMULATOR_STEPS)
    try:
        if not args.apk.is_file():
            raise Failed(f"No APK at {args.apk}. Build it with `python app/android/build.py`.")
        return 0 if (on_phone if args.serial else on_emulator)(args, steps) else 1
    except Failed as failure:
        print(f"FAIL: {failure}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
