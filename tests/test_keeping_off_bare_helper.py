"""Where an account turned its bare helper off, the host's key still signs the runner's push in.

An account whose bare `credential.helper` is set with nothing after it (`helper =`) has turned that key off — the way a person turns any git
key off — and its working authentication commonly stands in `credential.<url>.helper`, the key a sign-in helper writes for one host. The read
answers with both places and the push carries both, the host's key standing last for git to answer with. Git weighs a key's values in the
order they stand in the configuration, every one of them acting: a line of nothing turns the ones before it off, and a helper after it stands
again. The code before this carried each value back in the order it stands, so `helper =` followed by `helper = X` put both values back in the order they stand — the empty one between the switched-off program and the one the account turned on after it, where git weighs every value it is given and asks the helpers in that order, so the switched-off program was asked again. These tests hold that answer of the read (`keeping._account_config`) and of what
a push is given (`keeping._helpers`), against a host of the test's own making that no git of them dials and a helper that is never run: nothing
of the real account is read, and no real host is dialled. The push of the whole line, with the runner's project and origin, is held in
`tests/test_keeping_runner_line.py`."""

from __future__ import annotations

from pathlib import Path

import pytest

from poolhouse import keeping

OFF = "off.invalid"   # a host of this file's own naming, named in an address and dialled by no git of this file
SCOPED = f"credential.https://{OFF}.helper"   # the key the account's working authentication stands in, as its sign-in helper writes it
LOCAL = str(Path("/nowhere/of/the/test"))   # a local path an address of no kind, whose push needs no helper for any host


def _home_of(tmp_path: Path, name: str, *, bare: str, scoped: str = "") -> Path:
    """A temporary HOME whose global git configuration sets the bare `credential.helper` to ``bare`` — empty is the account's line of
    nothing, which turns it off — and the helper ``scoped`` under ``SCOPED`` where one is named, as the account's sign-in helper writes the
    host's key."""
    folder = tmp_path / name
    (folder / ".config").mkdir(parents=True, exist_ok=True)
    lines = ["[credential]", f"\thelper = {bare}" if bare else "\thelper ="]   # the bare key, set to nothing where none is named
    if scoped:
        lines += [f'[credential "https://{OFF}"]', f"\thelper = {scoped}"]   # the host's key, as the account's sign-in helper writes it
    (folder / ".gitconfig").write_text("\n".join(lines) + "\n", encoding="utf-8")   # every line stands on its own
    return folder


@pytest.fixture
def account(tmp_path, monkeypatch):
    """Move the account's places to a temporary HOME of this file's writing and point every way of finding them at it — ``HOME``,
    ``USERPROFILE``, `poolhouse.home`, and `git config`'s own place for the global file — so what a read answers can only be what this file
    wrote. ``account(bare, scoped)`` writes that configuration and answers ``(the home, the host's helper)``: a helper of the test's naming,
    which no git of these tests runs."""
    def set_up(bare: str = "", scoped: bool = True) -> tuple[Path, str]:
        helper = str(tmp_path / "the-account-own.sh")   # named, never run: no git of these tests dials its host
        folder = _home_of(tmp_path / "account", "account", bare=bare, scoped=helper if scoped else "")
        for each in ("HOME", "USERPROFILE"):
            monkeypatch.setenv(each, str(folder))
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(folder / ".gitconfig"))   # the file git reads as the account's, which is all of it
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")   # and nothing of the machine's own stands there either
        monkeypatch.delenv("GIT_CONFIG", raising=False)
        monkeypatch.delenv("GIT_CONFIG_NOSYSTEM", raising=False)
        monkeypatch.setattr(keeping.home, "user_home", lambda: folder)
        monkeypatch.setattr(Path, "home", lambda: folder)   # what python names the account's home, as `poolhouse.home` does
        return folder, helper

    return set_up


def _values(options: tuple[str, ...]) -> list[tuple[str, str]]:
    """The settings of `-c` pairs as ``(key, value)``: what git is given, in the order it reads it."""
    return [(word.partition("=")[0], word.partition("=")[2]) for _c, word in zip(*[iter(options)] * 2, strict=True)]   # every pair is `-c`, then its setting


@pytest.mark.parametrize("key", ("credential.helper", SCOPED))
def test_an_accounts_line_of_nothing_is_an_answer_of_none_and_not_no_line(account, key):
    """`credential.helper =` with nothing after it is how an account turns its bare helper off, and a value of nothing is an answer git
    gives: the read carries it back as an empty value, where `--get-all` — the read of the code before the fix — says nothing of the
    difference between that line and no line at all."""
    _home, helper = account(bare="", scoped=True)
    answer = keeping._account_config(key)
    assert answer == ([""] if key == "credential.helper" else [helper]), \
        f"the account's line of nothing reads as {answer!r} instead of an empty value for {key}"
    assert keeping._account_config("credential.https://nowhere-of-the-test.invalid.helper") == [], \
        "a key the account gives no line at all reads as no value"


def test_the_helpers_a_push_to_the_off_account_carries_are_its_host_key_standing_last(account):
    """What the runner's machine signs a push in with, for the host the account stands its authentication under: the bare key reset — its line
    of nothing turns the bare helpers off and nothing stands after it to turn one back on, so no value of the bare key is put back — and then
    that host's key reset and its helper standing last, which is what git answers with."""
    _home, helper = account(bare="", scoped=True)
    made = _values(keeping._helpers(f"https://{OFF}/nothing.git"))
    assert made == [("credential.helper", ""), (SCOPED, ""), (SCOPED, helper)], \
        f"what a detached runner's push is given to sign in with is not the account's own: {made}"


def test_the_helpers_a_local_path_carries_are_the_accounts_line_of_nothing_alone(account):
    """And the same account for an origin that is a local path, which needs no helper for any host: what its push is given is the bare key
    reset alone — the account's line of nothing turns its bare helpers off, so no value of the key is put back, and no host's key of the
    account's places reaches it or is put on its command line."""
    _home, helper = account(bare="", scoped=True)   # the same account, turned off and host-scoped
    made = _values(keeping._helpers(LOCAL))
    assert made == [("credential.helper", "")], \
        f"a local path of an account that turned its bare helper off is signed in with something else: {made}"
    assert helper not in "".join(word for _key, word in made), f"a host's helper stands in the settings of a local path: {made}"


def test_the_helpers_a_push_carries_the_accounts_own_values_weighed_as_git_weighs_them(account):
    """The order of the account's lines is git's order, and it weighs every one of them: `helper =` then `helper = X` under one key means the
    account turned the helpers before the line off and turned ``X`` back on after it — where the code before this carried both values back in
    order, and git weighs the empty one after it, so a program the account switched off answered the push again. Only the helpers that stand
    after the account's last line of nothing are put back: the bare key's `X` signs the push in, and a host's key whose last line is nothing
    — its helper switched off after it was named — is left reset with no value put back."""
    _home, helper = account()   # the fixture's HOME, which every read of this file answers of
    old, off_host = (tmp_path := Path(_home).parent) / "the-old-one.sh", tmp_path / "off-then-on.sh"   # paths of the test's naming only: no git of this file runs either
    (Path(_home) / ".gitconfig").write_text(
        f"[credential]\n\thelper = {old}\n\thelper =\n\thelper = {helper}\n"
        f'[credential "https://{OFF}"]\n\thelper = {off_host}\n\thelper =\n',   # the host's key too: a helper switched off after it was named
        encoding="utf-8")
    assert keeping._account_config("credential.helper") == [str(old), "", helper], \
        "the read itself still answers with every value the account stands, in git's order"
    made = _values(keeping._helpers(f"https://{OFF}/nothing.git"))
    assert made == [("credential.helper", ""), ("credential.helper", helper), (SCOPED, "")], \
        f"what a push of an account that turned a helper off and one back on is given is not the account's own: {made}"
