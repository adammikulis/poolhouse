"""app/android/phone_check.py checks the app on its own emulator, or on a named phone, where it reads, touches and photographs
nothing but the Poolhouse app.

The phone and emulator here are canned plumbing: stand-ins for `adb` that answer with fixed text and record what they were asked.
"""

from __future__ import annotations

import importlib.util
import re
import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load():
    spec = importlib.util.spec_from_file_location("android_phone_check", ROOT / "app" / "android" / "phone_check.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


check = load()

OURS = "app.poolhouse.phone/app.poolhouse.phone.MainActivity"


def window(focus: str = OURS, shade: str | None = "false", locked: bool = False) -> str:
    """Canned `dumpsys window` text with the lines the script reads."""
    text = f"  mCurrentFocus=Window{{1a u0 {focus}}}\n  isKeyguardShowing={'true' if locked else 'false'}\n"
    if shade is not None:
        text += f"  Window #4 Window{{2b u0 NotificationShade}}:\n    mViewVisibility=0x4\n    isVisible={shade}\n  Window #5 Window{{3c u0 StatusBar}}:\n    isVisible=true\n"
    return text


CLEAN = window()
NOT_ALONE = {
    "another app": window("com.example.bank/com.example.bank.Main"),
    "the lock screen": window(locked=True),
    "the shade or a lock window focused": window("NotificationShade", shade="true"),
    "a notification over the app": window(shade="true"),
    "no way to tell": window(shade=None),
}
TOUCHING = ("input ", "screencap")


class CannedPhone:
    """Answers `adb` with canned text; `windows` are given in turn and the last one stays."""

    def __init__(self, *windows: str, screen: tuple[str, ...] = (), raw: bytes = b""):
        self.windows, self.screen, self.raw = list(windows) or [CLEAN], list(screen), raw
        self.asked: list[str] = []

    def __call__(self, command, **_):
        assert command[1:3] == ["-s", "canned-serial"], "every request names the one phone"
        said = " ".join(command[3:])
        self.asked.append(said)
        out = b""
        if said == "shell dumpsys window":
            out = (self.windows.pop(0) if len(self.windows) > 1 else self.windows[0]).encode()
        elif said == "exec-out screencap":
            out = self.raw
        elif said.startswith("exec-out uiautomator"):
            words = self.screen.pop(0) if len(self.screen) > 1 else (self.screen[0] if self.screen else "")
            # Between the app's bars, as everything that can be tapped is.
            nodes = "".join(f'<node text="{word}" package="app.poolhouse.phone" bounds="[0,{600 + i * 100}][100,{650 + i * 100}]" />'
                            for i, word in enumerate(words.split("|")))
            other = '<node text="canned private text" package="com.example.bank" bounds="[0,0][1,1]" />'
            out = f"<?xml version='1.0'?><hierarchy>{nodes}{other}</hierarchy>dumped".encode()
        elif said == "shell wm size":
            out = b"Physical size: 1080x2400\n"
        elif said.startswith("shell pm list packages"):
            out = b"package:app.poolhouse.phone\n"
        elif said.startswith("shell pidof"):
            out = b"4242\n"
        elif said.startswith("logcat"):
            out = b"canned log line\n"
        return subprocess.CompletedProcess(command, 0, out, b"")


def phone(canned: CannedPhone):
    return check.Phone("canned-serial", Path("adb"), run=canned)


def raw(width: int, height: int) -> bytes:
    return struct.pack("<IIII", width, height, 1, 0) + bytes(width * height * 4)


@pytest.mark.parametrize("why", sorted(NOT_ALONE))
def test_nothing_is_typed_tapped_or_photographed_unless_the_app_is_alone_on_the_screen(tmp_path, why):
    canned = CannedPhone(NOT_ALONE[why], raw=raw(4, 100))
    subject = phone(canned)
    assert not subject.tap(check.Node("Send", "", 0, 0, 10, 10))
    assert not subject.back()
    assert not subject.type_text("canned")
    assert not subject.screenshot(tmp_path / "picture.png")
    assert not (tmp_path / "picture.png").exists()
    assert not [said for said in canned.asked if any(word in said for word in TOUCHING)], canned.asked


@pytest.mark.parametrize("why", ["another app", "the lock screen", "the shade or a lock window focused"])
def test_the_screen_is_not_read_when_the_app_is_not_in_front(why):
    canned = CannedPhone(NOT_ALONE[why], screen=("Chats",))
    assert phone(canned).nodes() is None
    assert not [said for said in canned.asked if "uiautomator" in said]


def test_only_the_apps_own_text_is_read_from_the_screen():
    assert [node.words for node in phone(CannedPhone(screen=("Chats|Pool",))).nodes()] == ["Chats", "Pool"]


def test_an_empty_field_of_the_page_is_known_by_its_label():
    canned = CannedPhone()

    def field(command, **more):
        if " ".join(command[3:]).startswith("exec-out uiautomator"):
            node = '<node text="" content-desc="" hint="Message" package="app.poolhouse.phone" bounds="[0,0][1,1]"/>'
            return subprocess.CompletedProcess(command, 0, f"<?xml version='1.0'?><hierarchy>{node}</hierarchy>".encode(), b"")
        return canned(command, **more)

    assert [node.words for node in check.Phone("canned-serial", Path("adb"), run=field).nodes()] == ["Message"]


def test_a_screen_dump_that_declares_an_entity_is_not_read():
    canned = CannedPhone()

    def hostile(command, **more):
        if " ".join(command[3:]).startswith("exec-out uiautomator"):
            dump = b'<?xml version="1.0"?><!DOCTYPE hierarchy [<!ENTITY a "b">]><hierarchy><node text="&a;" package="app.poolhouse.phone" bounds="[0,0][1,1]"/></hierarchy>'
            return subprocess.CompletedProcess(command, 0, dump, b"")
        return canned(command, **more)

    assert check.Phone("canned-serial", Path("adb"), run=hostile).nodes() == []


def test_a_picture_is_dropped_when_something_appears_while_it_is_taken(tmp_path):
    canned = CannedPhone(CLEAN, NOT_ALONE["a notification over the app"], raw=raw(4, 100))
    assert not phone(canned).screenshot(tmp_path / "picture.png")
    assert "exec-out screencap" in canned.asked and not (tmp_path / "picture.png").exists()


def test_a_picture_is_saved_without_the_status_bar(tmp_path):
    assert phone(CannedPhone(raw=raw(4, 100))).screenshot(tmp_path / "picture.png")
    data = (tmp_path / "picture.png").read_bytes()
    assert data.startswith(b"\x89PNG") and struct.unpack(">II", data[16:24]) == (4, 94)


def test_a_picture_of_its_own_emulator_is_the_whole_screen(tmp_path):
    subject = check.OwnEmulator("canned-serial", Path("adb"), CannedPhone(raw=raw(4, 100)))
    assert subject.screenshot(tmp_path / "picture.png")
    assert struct.unpack(">II", (tmp_path / "picture.png").read_bytes()[16:24]) == (4, 100)


#: Everything a run may ask of a person's phone.
ALLOWED = (
    r"install -r \S+", r"shell am start -n app\.poolhouse\.phone/\.MainActivity",
    r"shell dumpsys window", r"shell pm list packages --user 0 app\.poolhouse", r"shell pidof app\.poolhouse\.phone app\.poolhouse\.phone:node",
    r"logcat -d --pid=4242", r"exec-out uiautomator dump /dev/tty", r"exec-out screencap", r"shell input tap \d+ \d+",
    r"shell input keyevent KEYCODE_BACK", r"shell input text .+",
)


def checking(subject, out: Path, **more):
    clock = iter(range(0, 100_000))
    return check.Check(subject, out.parent / "app.apk", out, patience=100, pause=lambda _: None, clock=lambda: next(clock), say=lambda _: None,
                       **more)


def test_a_whole_run_on_a_phone_asks_it_only_about_the_app(tmp_path):
    screen = "Chat|Jobs|Pool|Studio|Settings|Devices|Models|Link a computer|Models on this phone|Gemma 4 E2B · in use|" \
             "Chat with Gemma 4 E2B|Message|Send|391"
    canned = CannedPhone(screen=(screen,), raw=raw(4, 100))
    run = checking(phone(canned), tmp_path / "out")
    emulator_only = ("quiet", "scan", "link", "join", "boot", "swipe", "off")
    assert run.run([step for step in check.STEPS if step not in emulator_only]), (tmp_path / "out" / "report.txt").read_text(encoding="utf-8")
    strange = [said for said in canned.asked if not any(re.fullmatch(pattern, said) for pattern in ALLOWED)]
    assert not strange, strange


@pytest.mark.parametrize("step", ["scan", "link"])
def test_no_link_is_made_on_a_persons_phone(tmp_path, step):
    canned = CannedPhone(screen=("Pool|Devices|Scan the code|Link|Check the words|They match",), raw=raw(4, 100))
    run = checking(phone(canned), tmp_path / "out", sample=check.Sample("poolhouse://link?canned", tmp_path / "code.png"))
    assert not run.run([step])
    assert "link it to your computer by hand" in (tmp_path / "out" / "report.txt").read_text(encoding="utf-8")
    assert not canned.asked, canned.asked


class CannedEmulator(CannedPhone):
    """Canned `adb` for the check's own emulator: Android asks for the camera when the scanner opens."""

    SCREEN = "Pool|Devices|Scan the code|Check the words|They match|Linked computer|Unlink|Link a computer|Link|Jobs"
    SCAN = "shell input tap 50 825"

    def __init__(self, *windows: str):
        super().__init__(*windows, screen=(self.SCREEN,), raw=raw(4, 100))
        self.asking = False

    def __call__(self, command, **named):
        said = " ".join(command[3:])
        if self.asking and said == "shell dumpsys window":
            self.asked.append(said)
            return subprocess.CompletedProcess(command, 0, window(f"{check.PERMISSIONS}/.GrantActivity").encode(), b"")
        if self.asking and said.startswith("exec-out uiautomator"):
            self.asked.append(said)
            node = f'<node text="While using the app" package="{check.PERMISSIONS}" bounds="[0,900][100,950]" />'
            return subprocess.CompletedProcess(command, 0, f"<?xml version='1.0'?><hierarchy>{node}</hierarchy>".encode(), b"")
        done = super().__call__(command, **named)
        if said.startswith("shell input tap"):
            self.asking = said == self.SCAN
        return done


def own(canned: CannedPhone):
    return check.OwnEmulator("canned-serial", Path("adb"), canned)


def test_on_its_own_emulator_it_allows_the_camera_and_links_with_what_the_app_scanned(tmp_path):
    canned = CannedEmulator()
    run = checking(own(canned), tmp_path / "out", sample=check.Sample("poolhouse://link?canned", tmp_path / "code.png"))
    assert run.run(["scan"]), (tmp_path / "out" / "report.txt").read_text(encoding="utf-8")
    assert "shell input tap 50 925" in canned.asked, "Android's question about the camera was not answered"
    report = (tmp_path / "out" / "report.txt").read_text(encoding="utf-8")
    assert "Android asked about the camera" in report and "read the join code from its camera" in report
    assert (tmp_path / "out" / "07-camera-question.png").is_file()


class CannedComputer:
    """A canned stand-in for `pool_computer.PoolComputer`: it starts no node; its members are what the test gives it."""

    def __init__(self, picture: Path, reach: str):
        picture.write_bytes(b"canned picture of a join code")
        self.picture, self.reach = picture, reach

    def invite(self) -> str:
        return "192.0.2.5:4000"

    def members(self) -> list[dict]:
        return [{"name": "canned phone", "connected": self.reach != "none", "reach": self.reach}]

    def own_name(self) -> str:
        return "canned computer"


@pytest.mark.parametrize("reach, holds", [("channel", True), ("none", False)])
def test_joining_holds_only_when_the_computer_reaches_the_phone_that_joined(tmp_path, reach, holds):
    screen = "Pool|Join another pool|Scan a code|192.0.2.5:4000|Join that pool|canned computer|Jobs"
    canned = CannedPhone(screen=(screen,), raw=raw(4, 100))
    camera = tmp_path / "camera.png"
    run = checking(own(canned), tmp_path / "out", computer=CannedComputer(tmp_path / "join.png", reach), camera=camera)
    assert run.run(["join"]) is holds, (tmp_path / "out" / "report.txt").read_text(encoding="utf-8")
    assert camera.read_bytes() == b"canned picture of a join code", "the camera was not shown the computer's join code"
    report = (tmp_path / "out" / "report.txt").read_text(encoding="utf-8")
    assert "the computer lists the phone as a member" in report
    assert ("the phone lists the computer" in report) is holds


def test_no_pool_is_joined_on_a_persons_phone(tmp_path):
    canned = CannedPhone(screen=("Pool|Join another pool",), raw=raw(4, 100))
    run = checking(phone(canned), tmp_path / "out", computer=CannedComputer(tmp_path / "join.png", "direct"))
    assert not run.run(["join"])
    assert "join your computer's by hand" in (tmp_path / "out" / "report.txt").read_text(encoding="utf-8")
    assert not canned.asked, canned.asked


class Reloading(CannedPhone):
    """Canned `adb`: after a link is opened the old page is still shown for a few reads, then the reloaded one with the address filled in."""

    OLD = "Link a computer|Link|Jobs"
    NEW = "10.0.2.2:54321|Link|Link a computer|Check the words|They match|Linked computer|Unlink|Jobs"

    def __init__(self):
        super().__init__(screen=(self.OLD, self.OLD, self.OLD, self.OLD, self.NEW), raw=raw(4, 100))
        self.shown, self.pressed_on_the_new_page = "", []

    def __call__(self, command, **named):
        done = super().__call__(command, **named)
        said = " ".join(command[3:])
        if said.startswith("exec-out uiautomator"):
            self.shown = done.stdout.decode()
        elif said.startswith("shell input tap"):
            self.pressed_on_the_new_page.append("10.0.2.2:54321" in self.shown)
        return done


def test_an_opened_link_is_pressed_only_once_the_reloaded_page_has_filled_it_in(tmp_path):
    canned = Reloading()
    offer = check.Sample("poolhouse://link?v=1&at=10.0.2.2%3A54321&code=canned", tmp_path / "code.png")
    run = checking(own(canned), tmp_path / "out", sample=offer)
    assert run.run(["link"]), (tmp_path / "out" / "report.txt").read_text(encoding="utf-8")
    assert canned.pressed_on_the_new_page[0], "Link was pressed on the page from before the link was opened"


def test_a_failed_step_leaves_a_picture_only_on_its_own_emulator(tmp_path):
    for name, subject, mine in (("emulator", own, True), ("phone", phone, False)):
        canned = CannedPhone(screen=("Canned screen with nothing the step waits for",), raw=raw(4, 100))
        run = checking(subject(canned), tmp_path / name)
        assert not run.run(["models"])
        assert (tmp_path / name / "models-failed.png").is_file() is mine
        assert ("exec-out screencap" in canned.asked) is mine, "a person's phone is not photographed"


def test_its_own_emulator_is_woken_and_brought_back_by_itself(tmp_path):
    canned = CannedPhone(*[NOT_ALONE["the lock screen"]] * 40, CLEAN, screen=("Chat|Jobs|Pool|Models|Models on this phone|Gemma 4 E2B",),
                         raw=raw(4, 100))
    said: list[str] = []
    clock = iter(range(0, 100_000, 5))
    run = check.Check(own(canned), tmp_path / "app.apk", tmp_path / "out", patience=1000, pause=lambda _: None,
                      clock=lambda: next(clock), say=said.append)
    assert run.run(["models"]), said
    assert "shell input keyevent KEYCODE_WAKEUP" in canned.asked and "shell wm dismiss-keyguard" in canned.asked
    assert not [line for line in said if line.startswith("WAITING")]


def test_a_step_the_readme_table_names_is_not_checkable_and_never_passed(tmp_path):
    canned = CannedPhone()
    run = checking(own(canned), tmp_path / "out", blocked={"chat": "Canned limit"})
    assert run.run(["chat"])
    assert (run.passed, run.unchecked) == ([], ["chat"])
    assert "NOT CHECKABLE HERE chat: Canned limit" in (tmp_path / "out" / "report.txt").read_text(encoding="utf-8")
    assert not canned.asked, "nothing is done for a step the emulator cannot show"


def test_the_limits_are_read_from_the_readme_and_all_of_them_are_printed(tmp_path):
    start, end = check.LIMITS
    readme = tmp_path / "README.md"
    readme.write_text(f"# x\n{start}\n| Not shown | Steps | Why | On a real phone |\n|---|---|---|---|\n"
                      f"| Canned speed | chat, download | canned why | canned command |\n| Canned optics | none | canned lens | canned look |\n{end}\n",
                      encoding="utf-8")
    rows = check.limits(readme)
    assert [(row.name, row.steps) for row in rows] == [("Canned speed", ("chat", "download")), ("Canned optics", ())]
    run = checking(own(CannedPhone()), tmp_path / "out")
    check.emulator_report(run, rows)
    report = (tmp_path / "out" / "report.txt").read_text(encoding="utf-8")
    assert "Canned speed: canned why On a phone: canned command" in report and "Canned optics: canned lens" in report
    repository = check.limits()
    assert repository and all(row.name and row.why and row.real for row in repository)
    assert len({row.name for row in repository}) == len(repository)
    with pytest.raises(check.Failed, match="no table"):
        readme.write_text("no table", encoding="utf-8")
        check.limits(readme)


@pytest.mark.parametrize("named, target, steps", [([], "on_emulator", check.EMULATOR_STEPS),
                                                  (["--serial", "canned-serial"], "on_phone", check.PHONE_STEPS)],
                         ids=["no-serial", "serial"])
def test_the_emulator_is_the_default_and_a_phone_is_used_only_when_named(tmp_path, monkeypatch, named, target, steps):
    ran: list = []
    for name in ("on_emulator", "on_phone"):
        monkeypatch.setattr(check, name, lambda args, asked, name=name: ran.append((name, asked)) or True)
    apk = tmp_path / "app.apk"
    apk.write_bytes(b"canned")
    assert check.main([*named, "--apk", str(apk), "--out", str(tmp_path / "out")]) == 0
    assert ran == [(target, list(steps))]


def test_the_sample_computer_is_stopped_however_the_linking_ends(tmp_path):
    ended: list[int] = []

    def start(command, stdout, **_):
        Path(command[-1]).write_bytes(b"canned picture")
        stdout.write(b"link for 10.0.2.2: poolhouse://link?canned\nsample computer ready on 127.0.0.1:1\n")
        stdout.flush()
        return type("Canned", (), {"pid": 7, "poll": lambda self: None})()

    classpath = tmp_path / "classpath.txt"
    classpath.write_text("canned.jar", encoding="utf-8")
    with pytest.raises(RuntimeError), check.sample_computer(classpath, tmp_path, tmp_path / "out", start, ended.append) as offer:
        assert offer == check.Sample("poolhouse://link?canned", tmp_path / "out" / "join-code.png")
        raise RuntimeError("the linking broke")
    assert ended == [7]


def test_a_person_is_asked_to_unlock_once_and_nothing_is_done_for_them(tmp_path):
    canned = CannedPhone(NOT_ALONE["the lock screen"])
    clock = iter(range(0, 100_000, 10))
    said: list[str] = []
    run = check.Check(phone(canned), tmp_path / "app.apk", tmp_path / "out", patience=100, pause=lambda _: None, clock=lambda: next(clock), say=said.append)
    assert not run.run(["models"])
    assert len([line for line in said if line.startswith("WAITING")]) == 1
    assert not [asked for asked in canned.asked if any(word in asked for word in (*TOUCHING, "uiautomator", "dismiss-keyguard"))]


def test_another_apps_package_is_never_installed(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(check, "find_sdk", lambda asked: tmp_path / "sdk")
    monkeypatch.setattr(check, "apk_package", lambda apk, sdk: "com.example.other")
    monkeypatch.setattr(check, "Check", lambda *_: pytest.fail("a check of the phone was started"))
    (tmp_path / "other.apk").write_bytes(b"canned")
    assert check.main(["--serial", "canned-serial", "--apk", str(tmp_path / "other.apk"), "--out", str(tmp_path / "out")]) == 1
    assert "nothing was installed" in capsys.readouterr().err


def test_the_check_uses_the_sdk_named_else_this_computers_else_fetches_adb_and_aapt_into_the_builds_own(tmp_path, monkeypatch):
    sdk = tmp_path / "mine"
    for package in ("build-tools/36.0.0", "platform-tools"):
        (sdk / package).mkdir(parents=True)
        (sdk / package / "package.xml").write_text("<repository/>", encoding="utf-8")
    monkeypatch.setenv("ANDROID_HOME", str(sdk))
    monkeypatch.setattr(sys, "path", list(sys.path))
    assert check.find_sdk(tmp_path / "named") == tmp_path / "named"
    assert check.find_sdk(None) == sdk
    monkeypatch.setenv("ANDROID_HOME", str(tmp_path / "empty"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    import android_tools

    asked: list = []
    monkeypatch.setattr(android_tools, "provide_sdk", lambda root, names, refused: asked.append((root, names)) or root)
    assert check.find_sdk(None) == tmp_path / "local" / "poolhouse-android" / "sdk"
    assert asked[0][1] == ("build-tools", "platform-tools")
    monkeypatch.setattr(android_tools, "provide_sdk", lambda root, names, refused: (_ for _ in ()).throw(android_tools.Missing("downloads are off")))
    with pytest.raises(check.Failed, match="downloads are off"):
        check.find_sdk(None)


class Scrolled(CannedPhone):
    """Canned `adb`: the button is off the screen, where the page says ``away`` of its bounds, until the page is moved."""

    def __init__(self, away: str):
        super().__init__()
        self.bounds = away

    def __call__(self, command, **named):
        said = " ".join(command[3:])
        if said.startswith("exec-out uiautomator"):
            self.asked.append(said)
            node = f'<node text="Turn off" package="app.poolhouse.phone" bounds="{self.bounds}" />'
            return subprocess.CompletedProcess(command, 0, f"<?xml version='1.0'?><hierarchy>{node}</hierarchy>".encode(), b"")
        done = super().__call__(command, **named)
        if said.startswith("shell input swipe"):
            self.bounds = "[0,1000][100,1100]"
        return done


@pytest.mark.parametrize(("away", "toward"), [("[0,0][0,0]", "below"), ("[0,63][1080,63]", "above"), ("[0,100][300,180]", "above")])
def test_a_button_off_the_screen_is_scrolled_to_before_it_is_tapped(tmp_path, away, toward):
    canned = Scrolled(away)
    checking(own(canned), tmp_path / "out").press("Turn off")
    swipes = [said.split() for said in canned.asked if said.startswith("shell input swipe")]
    assert [said for said in canned.asked if said.startswith("shell input tap")] == ["shell input tap 50 1050"], canned.asked
    start, end = int(swipes[0][4]), int(swipes[0][6])
    assert (start > end) == (toward == "below"), "the finger moves against the way the page has to go"


class CannedNode(CannedPhone):
    """Canned `adb` for the check's own emulator with a node on it: it runs or not, a restart starts it or not, and a swipe up
    removes the app from recents. The app shows its places while the node runs, and the button that turns it on while it does not."""

    RUNNING, STOPPED = "Pool|Add a device|Turn off|Jobs", "Turn on|This phone as a node"

    def __init__(self, *, starts_at_boot: bool = True, opened_at_boot: bool = False, survives_swipe: bool = True,
                 starts_when_opened: bool = False, starts_when_reopened: bool = True):
        super().__init__(screen=(self.RUNNING,), raw=raw(4, 100))
        self.starts_at_boot, self.opened_at_boot, self.survives_swipe = starts_at_boot, opened_at_boot, survives_swipe
        self.starts_when_opened, self.starts_when_reopened = starts_when_opened, starts_when_reopened
        self.stopped = False
        self.node, self.boots, self.recent, self.off, self.opened, self.idle = "77", 1, True, False, False, ""

    def __call__(self, command, **named):
        said = " ".join(command[3:])
        self.screen = [self.RUNNING if self.node else self.STOPPED]
        out = None
        if said.startswith("shell run-as"):
            self.node, self.off, out = "", False, ""
        elif said.startswith("shell am force-stop"):
            self.node, self.idle, self.stopped, out = "", "", True, ""
        elif said.startswith("shell am start -n") and self.stopped:
            self.node, self.stopped = "88" if self.starts_when_reopened else "", False
        elif said.startswith("shell am start -a android.intent.action.VIEW"):
            self.node, out = "77" if self.starts_when_opened else "", ""
        elif said.startswith("shell pidof"):
            out = f"{self.node or self.idle}\n" if self.node or self.idle else ""
        elif said == "shell dumpsys activity services app.poolhouse.phone":
            out = "  * ServiceRecord{1 u0 app.poolhouse.phone/.bridge.NodeService}\n" if self.node else "  (nothing)\n"
        elif said.startswith("shell cat /proc/net/tcp"):
            row = "   0: 00000000000000000000000000000000:1D17 00000000000000000000000000000000:0000 0A 0 0 0\n"
            out = "  sl  local_address rem_address st\n" + (row if self.node else "")
        elif said.startswith("shell getprop sys.boot_completed"):
            out = f"1\nboot-{self.boots}\n"
        elif said == "reboot":
            self.boots, self.opened = self.boots + 1, self.opened_at_boot
            self.node = "" if self.off or not self.starts_at_boot else str(77 + self.boots)
            # The process that asked whether to start the node stays, whatever it answered.
            self.idle = "66" if self.off else ""
            out = ""
        elif said == "shell dumpsys activity activities":
            out = "  * ActivityRecord{1 u0 app.poolhouse.phone/.MainActivity t1}\n" if self.opened else ""
        elif said == "shell dumpsys activity recents":
            out = "  * Recent #0: Task{2 #5 A=10123:app.poolhouse.phone}\n" if self.recent else "  * Recent #0: Task{1 A=launcher}\n"
        elif said.startswith("shell input swipe"):
            self.recent = False
            if not self.survives_swipe:
                self.node = ""
            out = ""
        elif said == "logcat -d -s PoolhouseNode":
            out = "I PoolhouseNode: the node is off: not started\n" if self.off else ""
        if out is None:
            done = super().__call__(command, **named)
            if said.startswith("shell input tap"):
                pressed = self.screen[0].split("|")[(int(said.split()[-1]) - 600) // 100]
                if pressed in ("Turn off", "Turn on"):
                    self.off = pressed == "Turn off"
                    self.node = "" if self.off else "90"
            return done
        self.asked.append(said)
        return subprocess.CompletedProcess(command, 0, out.encode(), b"")


def ran(tmp_path, canned, step):
    run = checking(own(canned), tmp_path / "out")
    ok = run.run([step])
    return ok, (tmp_path / "out" / "report.txt").read_text(encoding="utf-8")


def test_a_restart_must_start_the_node_with_no_screen_of_the_app_open(tmp_path):
    ok, report = ran(tmp_path / "good", CannedNode(), "boot")
    assert ok and "with the app never opened" in report, report
    ok, report = ran(tmp_path / "gone", CannedNode(starts_at_boot=False), "boot")
    assert not ok and "the node after the restart" in report, report
    ok, report = ran(tmp_path / "opened", CannedNode(opened_at_boot=True), "boot")
    assert not ok and "screen of the app is open" in report, report
    ok, report = ran(tmp_path / "shut", CannedNode(starts_when_reopened=False), "boot")
    assert not ok and "the node after the app was opened" in report, report


def test_swiping_the_app_away_must_leave_its_node_running(tmp_path):
    canned = CannedNode()
    ok, report = ran(tmp_path / "good", canned, "swipe")
    assert ok and "still runs" in report and "shell dumpsys activity recents" in canned.asked, report
    ok, report = ran(tmp_path / "gone", CannedNode(survives_swipe=False), "swipe")
    assert not ok and "stopped the node" in report, report


def test_off_stays_off_across_a_restart_and_on_brings_the_node_back(tmp_path):
    canned = CannedNode()
    ok, report = ran(tmp_path, canned, "off")
    assert ok, report
    assert "turned off and restarted: nothing of the node runs or listens" in report and "turned on again" in report
    assert canned.asked.index("reboot") < canned.asked.index("logcat -d -s PoolhouseNode"), "the restart is asked about after it"
    assert canned.node == "90"


def test_a_phone_in_no_pool_must_start_nothing_until_it_is_turned_on(tmp_path):
    canned = CannedNode()
    ok, report = ran(tmp_path / "good", canned, "quiet")
    assert ok and "nothing of the node runs or listens" in report and "turned on: the node runs" in report, report
    forgotten, opened = (next(i for i, said in enumerate(canned.asked) if said.startswith(words))
                         for words in ("shell run-as", "shell am start -a android.intent.action.VIEW"))
    assert forgotten < opened, "the phone is in no pool before the link is opened"
    ok, report = ran(tmp_path / "eager", CannedNode(starts_when_opened=True), "quiet")
    assert not ok and "nobody turned on" in report, report


def test_a_node_that_is_off_on_a_persons_phone_is_left_for_them_to_turn_on(tmp_path):
    canned = CannedPhone(screen=("Turn on|This phone as a node",), raw=raw(4, 100))
    run = checking(phone(canned), tmp_path / "out")
    assert not run.run(["models"])
    assert "its node is off" in (tmp_path / "out" / "report.txt").read_text(encoding="utf-8")
    assert not [said for said in canned.asked if said.startswith("shell input tap")], canned.asked


@pytest.mark.parametrize("step", ["quiet", "boot", "swipe", "off"])
def test_a_persons_phone_is_never_restarted_or_its_node_stopped(tmp_path, step):
    canned = CannedPhone(screen=("Pool|Turn off",), raw=raw(4, 100))
    run = checking(phone(canned), tmp_path / "out")
    assert not run.run([step])
    assert "only on the check's own emulator" in (tmp_path / "out" / "report.txt").read_text(encoding="utf-8")
    assert not canned.asked, canned.asked

