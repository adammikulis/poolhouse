"""A phone's daemon listens on loopback, which every app on the phone reaches: it tells an app that is not signed in nothing of the
device or its pool, and one app's wrong tickets do not keep the phone's own page out."""

from __future__ import annotations

from poolhouse.fleet import app_identity, settings
from poolhouse.fleet.launch_secret import HEADER as LAUNCH, LaunchSecret

PROVES = {"ok", "name", "slots", "free", "busy", "proof"}


def phone(serving):
    serving.ui.signed_only = True
    serving.ui.root = serving.files.parent  # where the daemon keeps the secret it proves itself with
    return serving


def test_an_app_that_is_not_signed_in_reads_nothing_of_the_phone_or_its_pool(serving):
    machine = phone(serving)
    for path in ("/ui/setup", "/ui/setup/members", "/ui/setup/suggest", "/ui/settings", "/ui/pool"):
        status, body, _ = machine.call(path)
        assert status == 401 and set(body) == {"error"}, (path, status, body)
    status, health, _ = machine.call("/health", headers={app_identity.HEADER: "c0ffee" * 6}, ui_header=False)
    assert status == 200 and set(health) == PROVES, health
    _, _, headers = machine.ticket_session()
    cookie = headers["Set-Cookie"].split(";")[0]
    status, body, _ = machine.call("/ui/setup/members", cookie=cookie)
    assert status == 200 and body["members"], body


def test_wrong_tickets_from_one_app_do_not_keep_the_phones_page_out(serving):
    machine = phone(serving)
    machine.ui.launch = LaunchSecret(machine.files.parent, machine.port)
    tickets, secrets = set(), set()
    for number in range(12):
        tickets.add(machine.call("/ui/session", method="POST", body={"ticket": f"wrong-{number}"})[0])
        secrets.add(machine.call("/ui/launch/ticket", method="POST", body={}, headers={LAUNCH: f"wrong-{number}"})[0])
    assert (tickets, secrets) == ({401, 429}, {403, 429}), "guessing is held off"
    status, issued, _ = machine.call("/ui/launch/ticket", method="POST", body={}, headers={LAUNCH: machine.ui.launch.value})
    assert status == 200, issued
    status, body, _ = machine.call("/ui/session", method="POST", body={"ticket": issued["ticket"]})
    assert status == 200 and body.get("signed_in") is not False, (status, body)


class Refused:
    """Canned: `/sys/class/power_supply` as Android shows it to an app, there and not to be listed."""

    def __init__(self, *_parts):
        pass

    def is_dir(self):
        return True

    def iterdir(self):
        raise PermissionError(13, "Permission denied", "/sys/class/power_supply")


def test_a_phone_that_lists_no_power_supply_to_an_app_still_gets_its_suggestions(monkeypatch):
    monkeypatch.setattr(settings.sys, "platform", "android")
    monkeypatch.setattr(settings, "Path", Refused)
    assert settings.suggest()["work_hours"].value is True, "a phone runs on a battery"

