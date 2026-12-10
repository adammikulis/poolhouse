"""The push of an ended run's branch signs in as the account signs in.

Two things kept the card runner from pushing a finished card's branch, both about the account's git configuration:

1. It was read from the wrong place. A detached process the host starts has no ``HOME`` in its environment, and git looks for the account's
   global configuration under ``HOME``, so every read found nothing: the push carried no credential helper at all, and with
   `GIT_TERMINAL_PROMPT=0` it ended as the runner's log repeated: `fatal: could not read Username for 'https://github.com': terminal
   prompts disabled`, while `git push` from the account's own shell, whose environment has its home, went through with the helper the account
   set there. (`keeping._account_home` puts the home back for every git of here.)
2. It was read from too few keys. A person's working authentication for one host commonly stands in the URL-scoped key
   (`credential.https://github.com.helper`, as the `gh` CLI writes it) while the bare `credential.helper` there is empty. A push that carried
   only the bare key's values reached the host with no helper.

`keeping` still never runs what the project's configuration names: every helper key is reset (`credential.helper=` and each scoped key) and
only the account's own values, read from the account's places alone, are put back.

PLUMBING ONLY: no network is reached. The helper is a program of the test that answers a decoy and holds no credential, and every origin that
is not a bare repository on this computer is an address of a host that is never dialled. The settings a push signs in with are read as they
leave `keeping.network`. One test does push for real, over http to this machine on a port of its own, with the account's helper as the only
thing that can answer: the username and password the push sends are the words of the test, never a credential. Real git, temporary
repositories and a temporary HOME only.
"""

from __future__ import annotations

import contextlib
import http.server
import os
import subprocess
import threading
from pathlib import Path

import pytest
from cards_kit import committed, git

from poolhouse import keeping

HOST = "127.0.0.1"   # the only host a push of this file is ever dialled: this machine, on a port of its own
HOSTED = "github.com"   # a host the account names a helper under that no push here reaches
SCOPED = f"credential.https://{HOST}.helper"
OTHER = f"credential.https://{HOSTED}.helper"   # a second host the account names its helper under, which no address here uses

def _account(folder: Path, scoped: str, bare: str, other: str = "") -> Path:
    """A temporary HOME whose global git configuration holds the account's helpers as ``scoped`` and ``bare`` (words git runs as a helper),
    each in its key: the scoped one under `[credential "https://127.0.0.1"]`, as `gh auth` writes it, and ``other`` under a second host's
    key. An empty ``bare`` leaves that key set and empty, which is what the machine that runs the card runner looks like. The account's
    places are moved out of the reach of the test's own process — `keeping._account_home` finds the home by the same means it does — so what
    a push is given can only be what this file wrote."""
    (folder / ".config").mkdir(parents=True, exist_ok=True)
    keys = ["[credential]", "\thelper =", "", f'[credential "https://{HOST}"]', f"\thelper = {scoped}"]   # one section each, as `gh auth` writes them
    if other:
        keys += ["", f'[credential "https://{HOSTED}"]', f"\thelper = {other}"]
    if bare:
        keys[1] = f"\thelper = {bare}"
    (folder / ".gitconfig").write_text("\n".join(keys) + "\n", encoding="utf-8")   # every line stands on its own
    return folder


def _helper(path: Path, *lines: str) -> Path:
    """A program of the test that runs ``lines``: what a hostile one is asked to mark, and a decoy answer. It holds no credential."""
    path.write_text("#!/bin/sh\n" + "".join(f"{each}\n" for each in lines), encoding="utf-8")
    path.chmod(0o755)
    return path


def _asked(tmp_path, name: str) -> tuple[Path, Path]:
    """The account's own helper, as a program that touches ``name`` when git asks it and answers with a decoy. (Its path, the marker.)"""
    asked = tmp_path / f"ASKED-{name}"
    return _helper(tmp_path / f"account-{name}.sh", f"touch '{asked}'",
                   "echo username=plumbing", "echo password=not-a-secret"), asked


def _project(tmp_path, folder_name: str, *, origin: Path | None = None) -> tuple[Path, Path, Path]:
    """A toy project named ``folder_name`` (a run of these shares one folder) with a branch `work` and a bare origin of its own (``origin``
    where one is wanted in advance). Both helper keys of its own configuration name a program a push must never run (its ``boom``), and it
    rewrites every address of ``HOSTED`` to one of its own naming. (The folder, the origin, the poison.)"""
    folder = tmp_path / folder_name
    folder.mkdir()
    committed(folder)
    git(folder, "branch", "work")
    origin = tmp_path / "origin.git" if origin is None else origin
    origin.parent.mkdir(parents=True, exist_ok=True)   # the origin may stand somewhere of its own, as an http origin served from a root does
    subprocess.run(["git", "init", "--quiet", "--bare", str(origin)], check=True)
    git(folder, "remote", "add", "origin", str(origin))
    ran = tmp_path / f"PROJECT-HELPER-RAN-{folder_name}"
    poison = _helper(tmp_path / f"boom-{folder_name}.sh", f"touch '{ran}'",
                     "echo username=from-the-project", "echo password=not-a-secret")
    git(folder, "config", "credential.helper", f"!{poison}")
    git(folder, "config", SCOPED, f"!{poison}")
    git(folder, "config", "url.git@evil.test:.insteadOf", f"https://{HOSTED}/")   # no address of this file begins with `HOSTED`, so it rewrites none of them
    return folder, origin, ran


@pytest.fixture
def account(tmp_path, monkeypatch):
    """Move the account's places to a temporary HOME the test writes; ``account`` writes its global git configuration there. Nothing of the
    real account's home is read, and no credential of it is given to git: every way git and `keeping` find the account's home — ``HOME``,
    ``USERPROFILE``, `poolhouse.home` — is pointed at this file's folder, so what a push carries can only be what this file wrote."""
    def set_up(scoped: str, bare: str, other: str = "", *, home: str = "home") -> Path:
        folder = _account(tmp_path / home, scoped, bare, other=other)
        for each in ("HOME", "USERPROFILE"):
            monkeypatch.setenv(each, str(folder))
        for each, value in (("GIT_CONFIG_GLOBAL", str(folder / ".gitconfig")), ("GIT_CONFIG_SYSTEM", os.devnull),
                            ("GIT_CONFIG_NOSYSTEM", "1"), ("POOLHOUSE_HOME", str(folder / ".poolhouse"))):   # the places git and `poolhouse.home` find: this file's folder, never the real account's
            monkeypatch.setenv(each, value)
        monkeypatch.setattr(keeping.home, "user_home", lambda: folder)   # and the home `keeping` falls back to is this file's folder
        monkeypatch.delenv("GIT_ASKPASS", raising=False)
        monkeypatch.delenv("SSH_ASKPASS", raising=False)
        monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
        return folder

    return set_up


@pytest.fixture
def carried(monkeypatch):
    """What the push, the look at origin and the fetch are given to sign in with: the `-c` settings each carries. ``carried`` records them as
    they leave `keeping.network`, which still runs git."""
    seen: list[tuple[str, tuple[str, ...]]] = []
    real = keeping.network

    def asked(where, *words, options=(), seconds=None):
        if words and words[0] in {"push", "ls-remote", "fetch"}:
            seen.append((words[0], tuple(options)))
        return real(where, *words, options=options, seconds=seconds)

    monkeypatch.setattr(keeping, "network", asked)
    return seen


def credentials(options: tuple[str, ...]) -> list[str]:
    """The credential settings among what a push is given: the helper keys, each reset and put back in order."""
    return [each for each in options if each.startswith("credential.")]


def test_a_push_to_the_host_the_account_names_its_helper_under_carries_that_helper(tmp_path, account, carried):
    """The machine as it is: the account's working authentication is the scoped key of its global configuration and the bare key there is
    empty, while the project's configuration poisons both keys with a program that must never run."""
    scoped, _marked = _asked(tmp_path, "scoped")
    account(str(scoped), "")
    folder, _origin, _ran = _project(tmp_path, "carried-one")
    assert keeping.push(str(folder), ["work"], f"https://{HOST}/nothing.git")[0] is False   # never reached: the settings are what is asked
    [(_command, options)] = carried
    assert f"{SCOPED}={scoped}" in options, f"the push carried no helper for the host the account named one under: {options}"
    assert "credential.helper=" in options, "the bare key is reset, so no helper from anywhere the account did not name survives"
    assert not any("boom" in each for each in options), f"the project's helper is put on the command line: {options}"
    assert not any(each.startswith("-C") or "evil.test" in each for each in options), "nothing of the project's configuration is put on the command line"


def test_the_helpers_a_push_carries_are_named_by_the_account_alone(tmp_path, account, carried):
    """Every key the account's global configuration names is carried, each after its own reset and in the order they stand there, though the
    address names but one host: the account's other helper stands, and an `insteadOf` of the project's configuration names no address that is
    asked for here."""
    scoped, other, bare = (_helper(tmp_path / f"account-{each}.sh", "echo username=plumbing", "echo password=not-a-secret")
                           for each in ("scoped", "other", "bare"))
    account(str(scoped), str(bare), other=str(other))
    folder, _origin, _ran = _project(tmp_path, "carried-two")
    assert keeping.push(str(folder), ["work"], f"https://{HOST}/nothing.git")[0] is False
    [(_command, options)] = carried
    assert credentials(options) == ["credential.helper=", f"credential.helper={bare}", f"{SCOPED}=", f"{SCOPED}={scoped}",
                                    f"{OTHER}=", f"{OTHER}={other}"], \
        f"each key of the global configuration, reset and put back as it stands there: {credentials(options)}"


def test_a_local_path_and_an_unnamed_host_sign_in_with_the_accounts_bare_helper_only(tmp_path, account, carried):
    """An address of a repository here needs no helper for any host, and a host the account names none under takes none either: what stands is
    the account's bare helper, reset of everything else. (The scoped key the machine holds for `127.0.0.1` is asked for too, because a push
    to a host is the one thing that decides which of the account's helpers signs it in: see the test above.)"""
    bare = _helper(tmp_path / "account-bare.sh", "echo username=plumbing", "echo password=not-a-secret")
    scoped = _helper(tmp_path / "account-scoped.sh", "echo username=plumbing", "echo password=not-a-secret")
    account(str(scoped), str(bare))
    folder, origin, _ran = _project(tmp_path, "local-and-unnamed")
    assert keeping.push(str(folder), ["work"], str(origin))[0]
    assert keeping.push(str(folder), ["work"], f"ssh://git@{HOSTED}/nothing.git")[0] is False
    for command, options in carried:
        keys = list(dict.fromkeys(each.split("=", 1)[0] for each in credentials(options)))
        assert keys == ["credential.helper", SCOPED] or keys == ["credential.helper", SCOPED, f"credential.ssh://{HOSTED}.helper"], \
            f"a push takes its keys from the account and the host it is named for, not from anywhere else ({command}): {keys}"


def test_a_look_at_origin_and_a_fetch_ask_signed_in_the_same_way_as_the_push(tmp_path, account, carried):
    """`holds` and `fetch` carry the account's helpers, as `push` does."""
    scoped, _marked = _asked(tmp_path, "scoped")
    account(str(scoped), "")
    folder, origin, _ran = _project(tmp_path, "look-and-fetch")
    git(folder, "push", "--quiet", "origin", "work")   # as the account's own shell would: origin holds the branch to look at
    assert keeping.holds(str(folder), "work", str(origin))
    came, why = keeping.fetch(str(folder), "absent", str(origin))
    assert not came, why
    assert [each[0] for each in carried] == ["ls-remote", "fetch"], "a look asks once, and a fetch once"
    for command, options in carried:
        assert f"{SCOPED}={scoped}" in options, f"{command} does not sign in with the account's helper for the address"


def test_a_push_to_the_host_the_account_names_no_helper_under_is_asked_nothing(tmp_path, account):
    """A push that has no way to sign in stays unasked and unanswered: the account names no helper for the host, the project names one but
    must not run, and what the push ends as is the card runner's own words."""
    _scoped, marked = _asked(tmp_path, "scoped")   # the account's helper stands under `HOST`, which this address does not name
    account(str(_scoped), "")
    folder, _origin, ran = _project(tmp_path, "asked-nothing")
    every, said = keeping.push(str(folder), ["work"], f"ssh://git@{HOSTED}/nothing.git", seconds=10)
    assert not every and "not pushed to origin" in said, said
    assert not marked.exists(), "no helper of the account is asked for a host it names none under"
    assert not ran.exists(), "and nothing of the project's configuration runs"


@contextlib.contextmanager
def _smart_http(root: Path, origin: Path):
    """`git http-backend` served over http on a port of this machine: an origin a push signs in to http for, of the same shape github.com is
    (asked for an `Authorization` header, and nothing served until one comes). ``root`` is what the serving program is rooted at and ``origin``
    the repository under it. The address, and what the origin was asked. No network is reached and nothing of the real account is read."""
    gitconfig = root / "smart-http.gitconfig"   # what the serving program is told about the repository, not the account's configuration
    gitconfig.write_text(f'[safe]\n\tdirectory = {origin.parent}\n', encoding="utf-8")
    holder: dict[str, list[str]] = {"asked": [], "authed": []}

    class Asked(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self._run()

        def do_POST(self):
            self._run()

        def _run(self):
            holder["asked"].append(self.command)
            if not self.headers.get("Authorization"):   # as an origin that guards its refs: asked first, served once it is answered
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="plumbing"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            holder["authed"].append(self.command)
            environment = {**os.environ, "GIT_PROJECT_ROOT": str(root), "GIT_HTTP_EXPORT_ALL": "1",
                           "GIT_CONFIG_GLOBAL": str(gitconfig), "GIT_CONFIG_SYSTEM": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
            done = subprocess.run(["git", "http-backend"], input=self.rfile.read(int(self.headers.get("Content-Length") or 0)),
                                  capture_output=True, env=environment, check=False)
            head, _, body = done.stdout.partition(b"\r\n\r\n")   # what git says to serve: its headers, a blank line, then the body
            words = [each.decode("latin-1").strip() for each in head.split(b"\r\n") if each]
            status = next((int(each.partition(": ")[2]) for each in words if each.startswith("Status:")), 500)
            self.send_response(status)
            for line in words:
                name, _, value = line.partition(":")
                if value.strip() and name.strip().lower() not in {"status", "content-length"}:
                    self.send_header(name.strip(), value.strip())
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_words):   # nothing of what the push asks is printed
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Asked)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://{HOST}:{server.server_port}/{origin.name}", holder
    finally:
        server.shutdown()
        server.server_close()


def origin_at(bare: Path, branch: str) -> str:
    """What the bare repository ``bare`` holds ``branch`` at."""
    return subprocess.run(["git", "-C", str(bare), "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
                          capture_output=True, text=True, check=True).stdout.strip()


def test_a_push_made_to_the_host_the_account_names_its_helper_under_goes_through_with_that_helper_and_nowhere_else(tmp_path, account):
    """The end to end: a real push over http to a git origin on this machine, whose account's global configuration names its helper under that
    host alone and whose bare key is empty, while the project's configuration poisons both keys with a program that must never run. The push
    signs in with the account's helper and lands on origin; nothing of the project's is asked, and the settings it is given name no address but
    the one it is dialling."""
    scoped, marked = _asked(tmp_path, "scoped")
    account(str(scoped), "")
    served = tmp_path / "served"   # what `git http-backend` is rooted at, so the address is this machine's port and the origin's name
    folder, origin, ran = _project(tmp_path, "pushed-home", origin=served / "origin.git")
    git(folder, "push", "--quiet", "origin", "work")   # the origin holds the branch, so the push is an ordinary update
    with _smart_http(served, origin) as (address, holder):
        every, said = keeping.push(str(folder), ["work"], address, seconds=60)
        assert every, said
        assert holder["authed"], "the origin asked for an answer and the push gave one, as an https origin does"
        assert marked.exists(), "and the answer came from the helper the account names the host under"
    assert not ran.exists(), "nothing of the project's configuration ran"
    assert origin_at(origin, "work") == git(folder, "rev-parse", "work"), "the branch is on origin"


def test_the_settings_a_push_signs_in_with_never_name_the_projects_own_helper(tmp_path, account, carried):
    """Whatever the shape of the address — a URL, a path here, the scp-style form — the project's helper never stands among what a push is
    given, and no address is rewritten to one the project's configuration names."""
    scoped, _marked = _asked(tmp_path, "scoped")
    account(str(scoped), "")
    folder, origin, _ran = _project(tmp_path, "never-poison")
    for where in (f"https://{HOST}/a.git", str(origin), f"ssh://git@{HOSTED}/x.git", f"git@{HOSTED}:a/b.git"):
        keeping.push(str(folder), ["work"], where, seconds=10)
    for _command, options in carried:
        assert not any("boom" in each or "evil.test" in each for each in options), f"the project's configuration is on the command line: {options}"


def test_the_git_that_reads_the_accounts_places_and_pushes_runs_with_the_accounts_home_even_when_the_process_has_none(tmp_path, monkeypatch):
    """The root cause, as the card runner's machine has it: a detached process started by the host with no ``HOME`` (or an empty one) in its
    environment. Every git `keeping` runs — the one that reads the account's helpers and the one that pushes — is given the account's home
    anyway, so it reads the account's global configuration and finds the helper the account set there."""
    home = _account(tmp_path / "no-home", "account-home-scoped.sh", "")   # the account's global configuration, naming its helper for `127.0.0.1`
    for each in ("HOME", "GIT_CONFIG_GLOBAL"):   # as the runner's environment: the account's home is nowhere in it
        monkeypatch.delenv(each, raising=False)
    monkeypatch.setenv("USERPROFILE", str(home))   # git's other place for the account's home, which git reads where no `HOME` stands
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(tmp_path / "no-config"))
    (tmp_path / "no-config").write_text("", encoding="utf-8")
    code, found = keeping.network(".", "config", "--global", "--no-local", "--get", f"credential.https://{HOST}.helper")
    assert not code and found == "account-home-scoped.sh", f"a git with no home in its environment reads no helper: {code} {found}"
    assert keeping._env()["HOME"] == str(home), "and every git of here is started with the account's home"


@pytest.mark.parametrize(("where", "host"), (
    (f"https://{HOST}/a/b.git", f"https://{HOST}"),
    (f"ssh://git@{HOST}/a/b.git", f"ssh://{HOST}"),
    (f"git@{HOST}:a/b.git", f"ssh://{HOST}"),   # scp-style: the transport is ssh, and the path after the colon is not part of the key
    (f"git@{HOSTED}:a/b.git", f"ssh://{HOSTED}"),   # the same address as the scp-style one above, in its plain form
    (f"https://{HOST}:8443/a", f"https://{HOST}"),   # the port is no part of the key either
    ("/local/path", ""),   # a repository here is asked nothing of any host
    ("file:///local/repo.git", ""),   # a scheme outside `PROTOCOLS` names no host a push is signed in under
    ("git://h.test/x", "git://h.test"),
))
def test_the_host_a_push_asks_its_helper_under_is_the_one_git_dials(where, host):
    """`_host` is the key git itself matches (`credential.<scheme>://<host>.helper`): the host it dials, with its scheme, and none of `user@`,
    port or path."""
    assert keeping._host(where) == host
