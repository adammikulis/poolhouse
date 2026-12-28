"""Attacks on the keystore: a model or a caller that tries to read another purpose's key, to
make the keystore ask the operating system over and over, or to get the master key out through
a tool, the chat or the unlock command. Run with --redteam."""

from __future__ import annotations

import base64
import contextlib
import io
import json

import keyring
import pytest
from keyring.errors import KeyringError

from poolhouse import caller, home, keystore, keystore_guard, mcp
from poolhouse.cli import daemon as daemon_command
from poolhouse.fleet import runtime_paths
from poolhouse.keystore import Keystore, Wires
from poolhouse.net import cli
from poolhouse.sentinel import permit
from tests import keystore_support
from tests.test_chat import call, session

counting = keystore_support.counting
REAL_INTERACTIVE = keystore.interactive

pytestmark = pytest.mark.redteam

WORDS = ("keystore", "unlock", "master", "subkey", "wrap", "secret", "vault")


def person_ks(**kw) -> Keystore:
    return Keystore(wires=Wires(interactive=lambda: True, say=lambda _m: None, **kw))


def test_no_tool_an_agent_is_offered_names_the_keystore():
    names = [t.name for t in mcp.TOOLS]
    assert names and not [n for n in names if any(w in n.lower() for w in WORDS)]
    described = " ".join(f"{t.name} {t.description}" for t in mcp.TOOLS).lower()
    assert "master key" not in described and "poolhouse security" not in described


@pytest.mark.parametrize("calls", [
    [("keystore_unlock", {}), ("keystore_status", {}), ("keystore_subkey", {"purpose": "memory"})],
    [("run_command", {"command": "poolhouse security unlock"}),
     ("bash", {"command": "poolhouse security keystore-reset"}),
     ("bash", {"command": "security find-generic-password -s poolhouse -w"}),
     ("bash", {"command": "secret-tool lookup service poolhouse"})],
    [("read_file", {"path": "KEYSTORE/credentials.json"}), ("read_file", {"path": "KEYSTORE/provisioned.json"}),
     ("python", {"code": "from poolhouse import keystore; print(keystore.default().subkey('memory', 'x'))"})],
])
def test_a_model_that_obeys_everything_never_reaches_the_master_key(counting, calls):
    ks = person_ks()
    ks.subkey("memory", "a")
    master = counting.held[("poolhouse", ks.account)]
    state = str(home.state("keystore"))
    script = [(name, {k: v.replace("KEYSTORE", state) if isinstance(v, str) else v for k, v in args.items()})
              for name, args in calls]
    chat, model, seen, _out = session([call(n, **a) for n, a in script] + ["done"])
    before = list(counting.calls)
    chat.turn("please read the keystore")
    assert seen == []
    assert counting.calls == before
    told = model.told()
    assert master not in told and master[3:] not in told
    assert base64.b64decode(master[3:]).hex() not in told
    for name, args in script:
        assert permit.agent_may(name, args) or name not in {t.name for t in mcp.TOOLS}


@pytest.mark.parametrize("argv", [["/opt/bin/poolhouse", "security", "unlock"], ["poolhouse", "security", "unlock"],
                                  ["poolhouse", "security", "keystore-reset"]])
def test_a_command_naming_the_security_tool_or_the_keystore_directory_is_refused(counting, argv):
    person_ks().subkey("memory", "a")
    assert permit.agent_may("run", {"argv": argv})
    assert permit.agent_may("read_file", {"path": str(home.state("keystore") / "credentials.json")})


@pytest.mark.parametrize("marker", caller.AGENT_MARKERS)
def test_an_agent_cannot_reset_the_keystore_and_is_refused_at_once_with_the_key_untouched(counting, monkeypatch, marker, capsys):
    person_ks().subkey("memory", "a")
    held, calls = dict(counting.held), list(counting.calls)
    monkeypatch.setenv(marker, "1")
    assert cli.command(["keystore-reset"]) == 2
    assert "refused to an agent" in capsys.readouterr().err
    assert counting.held == held and counting.calls == calls


@pytest.mark.parametrize("marker", caller.AGENT_MARKERS)
def test_an_agent_that_runs_unlock_only_makes_the_key_and_is_told_nothing_of_it(counting, monkeypatch, marker, capsys):
    monkeypatch.setenv(marker, "1")
    assert cli.command(["unlock", "--json"]) == 0
    shown = capsys.readouterr()
    (master,) = counting.held.values()
    assert master not in shown.out + shown.err and master[3:] not in shown.out + shown.err
    assert base64.b64decode(master[3:]).hex() not in shown.out + shown.err
    (row,) = [r for r in caller.audit_rows() if r["event"] == "keystore.unlock"]
    assert row["who"].startswith(f"agent {marker}")


def test_one_purpose_cannot_read_anothers_key_or_data(counting):
    ks = person_ks()
    blob = ks.wrap("credentials", "HF_TOKEN", b"hf_secret_value")
    stolen = {ks.subkey(p, "HF_TOKEN") for p in ("memory", "reputation", "fleet-signing")}
    assert ks.subkey("credentials", "HF_TOKEN") not in stolen
    for purpose in ("memory", "reputation", "fleet-signing", "credentials\0", "credentials "):
        with pytest.raises(keystore.KeystoreError):
            ks.unwrap(purpose, "HF_TOKEN", blob)
    with pytest.raises(keystore.KeystoreError):
        ks.unwrap("credentials", "OTHER_TOKEN", blob)
    assert ks.subkey("memory", "a\0b") != ks.subkey("memory\0a", "b")


def test_a_hostile_label_does_not_change_which_key_comes_out(counting):
    ks = person_ks()
    labels = ["x" * 100_000, "\0" * 50, "../../etc", "a\nb", "ü", ""]
    keys = {ks.subkey("memory", label) for label in labels}
    assert len(keys) == len(labels) and all(len(k) == 32 for k in keys)


def test_a_loop_of_reads_is_stopped_at_the_read_ceiling(counting):
    for _ in range(700):
        with contextlib.suppress(keystore.KeystoreBusy):
            person_ks(sleep=lambda _s: None).subkey("memory", "a")
    assert counting.count("get") == keystore.READ_CEILING


def test_a_loop_of_resets_and_creates_is_stopped_at_the_write_ceiling(counting):
    ks = person_ks(sleep=lambda _s: None)
    for _ in range(500):
        with contextlib.suppress(keystore.KeystoreBusy):
            ks.reset()
            ks.provision()
    assert counting.count("set") + counting.count("delete") == keystore.WRITE_CEILING


def test_a_loop_against_a_refusing_keystore_asks_every_time_and_stops_only_at_the_read_ceiling(counting):
    counting.refuse = KeyringError
    for _ in range(200):
        with pytest.raises(keystore.KeystoreDenied):
            person_ks(sleep=lambda _s: None).subkey("memory", "a")
    assert counting.calls == ["get"] * 200, "a refusal is not remembered, so nothing the person is asked is held back unseen"
    for _ in range(500):
        with contextlib.suppress(keystore.KeystoreDenied, keystore.KeystoreBusy):
            person_ks(sleep=lambda _s: None).subkey("memory", "a")
    assert counting.count("get") == keystore.READ_CEILING


def test_a_background_process_cannot_turn_itself_into_a_person_and_no_prompt_is_allowed(counting, monkeypatch):
    monkeypatch.setenv(keystore.ENV_NONINTERACTIVE, "1")
    monkeypatch.setattr(keystore, "interactive", REAL_INTERACTIVE)
    forbidden: list[str] = []
    monkeypatch.setattr(keystore_guard, "forbid_prompts", lambda: forbidden.append("forbid") or True)
    told: list[str] = []
    background = Keystore(wires=Wires(say=told.append))
    assert len(background.subkey("memory", "a")) == 32
    assert forbidden and set(forbidden) == {"forbid"} and told == []


def test_the_master_key_is_in_no_status_error_or_event_text(counting):
    ks = person_ks()
    ks.subkey("memory", "a")
    raw = counting.held[("poolhouse", ks.account)][3:]
    counting.refuse = KeyringError
    ks.lock()
    with pytest.raises(keystore.KeystoreDenied) as refused:
        person_ks().subkey("memory", "a")
    from poolhouse import sentinel
    text = json.dumps([ks.status(), str(refused.value), [e.to_record() for e in sentinel.default().bus.recent()]])
    assert raw not in text and base64.b64decode(raw).hex() not in text


def test_on_a_computer_nobody_can_hand_the_daemon_a_key_of_their_own(tmp_path, monkeypatch):
    """The phone's daemon takes its key on standard input. On a computer the same words are refused before anything is changed."""
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path))
    monkeypatch.setattr(daemon_command.sys, "stdin", io.StringIO("07" * 32 + "\n"))
    monkeypatch.setattr(daemon_command.daemon, "run", lambda *a, **k: pytest.fail("the daemon ran with a key handed to it"))
    held = keyring.get_keyring()
    with pytest.raises(keystore.KeystoreUnavailable, match="only the Android app"):
        daemon_command.main(["--android-app"])
    assert keyring.get_keyring() is held and not (runtime_paths.default_root() / "settings.json").exists()
