"""Nothing but the installed software on the real home touches the machine's own keystore, password dialogs or `security`.

2026-10-11: a dozen administrator-password dialogs (and, before, Keychain prompts) came up on the owner's Mac while workers ran
tests. The only guard had been an environment variable every process had to remember to set. These tests hold the structural
rule: `poolhouse.real_machine`, with no variable or argument that switches it on.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import keyring
import pytest
from keyring.backend import KeyringBackend
from real_machine_guard import is_the_real_thing

from poolhouse import accountroots, caller, keystore, real_machine

SRC = Path(__file__).resolve().parents[1] / "src" / "poolhouse"


class NotReallyMacOS(KeyringBackend):
    """A fake that carries the real macOS backend's module name and counts what it is asked."""

    __module__ = "keyring.backends.macOS"
    priority = 5  # type: ignore[assignment]
    asked: list[str] = []  # noqa: RUF012

    def get_password(self, service, username):
        self.asked.append("get")

    def set_password(self, service, username, password):
        self.asked.append("set")

    def delete_password(self, service, username):
        self.asked.append("delete")


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """A pretend real home, a pretend installed runtime inside it, and a state root that is a temporary directory: every
    condition holds except that the state root is the real home. The tests then move one condition at a time."""
    real = tmp_path / "account" / ".poolhouse"
    (real / "runtimes" / "id").mkdir(parents=True)
    monkeypatch.setattr(accountroots, "account_roots", lambda: (real, tmp_path / "cache"))
    monkeypatch.setattr(real_machine, "_under_test", lambda: False)
    monkeypatch.setattr(real_machine, "_module_file", lambda: real / "runtimes" / "id" / "poolhouse" / "real_machine.py")
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "elsewhere" / ".poolhouse"))
    NotReallyMacOS.asked = []
    keyring.set_keyring(NotReallyMacOS())
    return real


def test_a_real_backend_in_a_temporary_home_is_never_asked(machine, tmp_path):
    ks = keystore.Keystore(directory=tmp_path / "ks")
    assert not ks.available()
    assert ks.backend().startswith("none: this computer's own keystore is not used here")
    with pytest.raises(keystore.KeystoreUnavailable, match=r"not the installed Poolhouse|not your own"):
        ks.provision()
    with pytest.raises(keystore.KeystoreUnavailable):
        ks.subkey("memory", "owner")
    assert NotReallyMacOS.asked == []


def test_the_installed_software_on_the_real_home_does_use_it(machine, tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_HOME", str(machine))
    assert real_machine.allowed()
    assert keystore.Keystore(directory=tmp_path / "ks").available()


@pytest.mark.parametrize("which", ["a test run", "another state root", "not the installed copy"])
def test_each_condition_alone_is_enough_to_refuse(machine, monkeypatch, tmp_path, which):
    monkeypatch.setenv("POOLHOUSE_HOME", str(machine))
    assert real_machine.refusal() == ""
    if which == "a test run":
        monkeypatch.setattr(real_machine, "_under_test", lambda: True)
    elif which == "another state root":
        monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "other" / ".poolhouse"))
    else:
        monkeypatch.setattr(real_machine, "_module_file", lambda: tmp_path / "checkout" / "src" / "poolhouse" / "real_machine.py")
    assert real_machine.refusal()
    with pytest.raises(real_machine.Refused):
        real_machine.require("a thing")
    assert not keystore.Keystore(directory=tmp_path / "ks").available()


@pytest.mark.parametrize("name,value", [("POOLHOUSE_NO_REAL_KEYSTORE", "0"), ("POOLHOUSE_REAL_KEYSTORE", "1"),
                                        ("POOLHOUSE_INSTALLED", "1"), ("POOLHOUSE_RUNTIME", "installed"), ("CI", ""),
                                        ("HOME", "/nonexistent")])
def test_no_variable_turns_it_on_for_a_path_outside_the_real_home(machine, monkeypatch, tmp_path, name, value):
    monkeypatch.setenv(name, value)
    assert real_machine.refusal()
    assert not keystore.Keystore(directory=tmp_path / "ks").available()


@pytest.fixture
def packaged(machine, tmp_path, monkeypatch):
    """The packaged app a person opened: a frozen program whose modules are the files it unpacked for itself, on the real home."""
    unpacked = tmp_path / "temp" / "_MEI1"
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(unpacked), raising=False)
    monkeypatch.setattr(real_machine, "_module_file", lambda: unpacked / "poolhouse" / "real_machine.py")
    monkeypatch.setenv("POOLHOUSE_HOME", str(machine))
    for marker in caller.AGENT_MARKERS:
        monkeypatch.delenv(marker, raising=False)
    return machine


def test_the_packaged_app_on_the_real_home_is_the_installed_software(packaged):
    assert real_machine.refusal() == ""


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_the_packaged_app_elsewhere_runs_no_security_tool(packaged, monkeypatch, platform):
    monkeypatch.setattr(sys, "platform", platform)
    assert "not the one installed" in real_machine.refusal()


@pytest.mark.parametrize("which", ["a test run", "another state root", "an agent started it", "code it did not unpack"])
def test_a_packaged_program_is_refused_like_any_other(packaged, monkeypatch, tmp_path, which):
    if which == "a test run":
        monkeypatch.setattr(real_machine, "_under_test", lambda: True)
    elif which == "another state root":
        monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "other" / ".poolhouse"))
    elif which == "an agent started it":
        monkeypatch.setenv("CLAUDECODE", "1")
    else:
        monkeypatch.setattr(real_machine, "_module_file", lambda: tmp_path / "checkout" / "src" / "poolhouse" / "real_machine.py")
    assert real_machine.refusal()


def test_a_symlink_into_the_real_home_is_the_real_home_and_a_lookalike_is_not(machine, tmp_path, monkeypatch):
    link = tmp_path / "link"
    link.symlink_to(machine)
    monkeypatch.setenv("POOLHOUSE_HOME", str(link))
    assert real_machine.refusal() == ""
    lookalike = tmp_path / "temp" / "account" / ".poolhouse"
    lookalike.mkdir(parents=True)
    monkeypatch.setenv("POOLHOUSE_HOME", str(lookalike))
    assert real_machine.refusal()


def test_a_test_run_is_refused_without_any_seam():
    assert "test run" in real_machine.refusal()


def test_every_other_backend_keyring_ships_counts_as_real():
    class Future(KeyringBackend):
        __module__ = "keyring.backends.someday"
        priority = 1  # type: ignore[assignment]

        def get_password(self, service, username):
            return None

        def set_password(self, service, username, password):
            return None

    assert keystore.is_real(Future())
    assert not keystore.is_real(keyring.backends.fail.Keyring())


def test_a_test_that_resolves_the_real_keyring_fails_there():
    from keyring.backends import fail

    from tests.kit.keystore_guards import real_keystore_classes

    for cls in real_keystore_classes():
        try:
            ring = cls()
        except Exception:  # noqa: BLE001, S112 - a backend that cannot be built on this host cannot be resolved either
            continue
        keyring.set_keyring(ring)
        with pytest.raises(RuntimeError, match="resolved the real keyring backend"):
            keyring.get_keyring()
        break
    keyring.set_keyring(fail.Keyring())
    assert not is_the_real_thing(keyring.get_keyring())


# What may start `osascript`, `security` or macOS authorization. The first group asks first (`real_machine`); the second only shows
# a dialog or text, which the suite's PATH shims and the notifier shim check; none opens an administrator or Keychain prompt itself.
ASKS_FIRST = {
    "node_signing.py": "security find-certificate / import / add-trusted-cert",
}
NO_PROMPT = {
    "fleet/shard_split.py": "a pattern that keeps macOS-only code off other devices",
    "guard/shellcmds.py": "a list of commands the guard refuses",
    "keystore_guard.py": "tells macOS to fail an access that needs a dialog (SecKeychainSetUserInteractionAllowed)",
    "protectedwrites.py": "the shell-command classifier of the guard: names the interpreters whose inline code it reads, starts nothing",
    "sentinel/member_work.py": "patterns and command names the sentinel judges a member's work by, read as text and started never",
}
# The macOS tool spells these subcommands with a hyphen (`find-certificate`, `unlock-keychain`), so a message naming
# `poolhouse security unlock` is not one of them.
CALL = re.compile(r"""osascript|\[\s*["']security["']\s*,|(?<![-\w])security\s+(?:(?:find|add|delete|unlock|list|dump)-|(?:import|cms|authorizationdb)\b)"""
                  r"""|authtrampoline|administrator privileges|AuthorizationExecute|AuthorizationCreate|SecKeychain|SecItem""")


def _classification_key(tree: ast.Module) -> ast.Constant | None:
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    assignments = [node for node in tree.body if isinstance(node, ast.Assign)
                   and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                   and node.targets[0].id == "INLINE" and isinstance(node.value, ast.Dict)]
    if len(assignments) != 1:
        return None
    assignment = assignments[0]
    if not all(isinstance(node, ast.Constant) and isinstance(node.value, str)
               for node in [*assignment.value.keys, *assignment.value.values]):
        return None
    keys = [key for key, value in zip(assignment.value.keys, assignment.value.values, strict=True)
            if isinstance(key, ast.Constant) and key.value == "osascript"
            and isinstance(value, ast.Constant) and value.value == "-e"]
    if len(keys) != 1:
        return None
    dynamic = {"subprocess", "ctypes", "objc", "importlib", "eval", "exec", "compile", "__import__", "getattr",
               "setattr", "delattr", "globals", "locals", "vars", "__builtins__", "system", "popen"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in dynamic:
            return None
        if isinstance(node, ast.alias) and (node.name.split(".")[0] in dynamic
                or node.name.startswith(("spawn", "exec", "posix_spawn", "create_subprocess"))):
            return None
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in dynamic:
            return None
        if isinstance(node, ast.Attribute) and (node.attr in {"system", "popen"}
                or node.attr.startswith(("spawn", "exec", "posix_spawn", "create_subprocess"))):
            return None
        if isinstance(node, ast.arg) and node.arg == "INLINE":
            return None
        if isinstance(node, (ast.Global, ast.Nonlocal)) and "INLINE" in node.names:
            return None
        if not isinstance(node, ast.Name) or node.id != "INLINE" or node is assignment.targets[0]:
            continue
        parent = parents[node]
        expression = parents.get(parent) if isinstance(parent, ast.Attribute) else parent
        expected = ("verb not in INLINE" if isinstance(parent, ast.Compare) else "INLINE.get(verb, '')")
        if ast.dump(expression) != ast.dump(ast.parse(expected, mode="eval").body):
            return None
        scope = parent
        while scope in parents and not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = parents[scope]
        if not isinstance(scope, ast.FunctionDef) or scope.name != "_code" or parents.get(scope) is not tree:
            return None
    return keys[0]


def calls_machine(source: str) -> bool:
    try:
        key = _classification_key(ast.parse(source))
    except SyntaxError:
        return bool(CALL.search(source))
    if key is not None:
        lines = source.encode("utf-8").splitlines(keepends=True)
        start = sum(map(len, lines[:key.lineno - 1])) + key.col_offset
        end = sum(map(len, lines[:key.end_lineno - 1])) + key.end_col_offset
        data = source.encode("utf-8")
        source = (data[:start] + b" " * (end - start) + data[end:]).decode("utf-8")
    return bool(CALL.search(source))


def sources_that_call() -> set[str]:
    return {path.relative_to(SRC).as_posix() for path in SRC.rglob("*.py")
            if path.name != "real_machine.py" and calls_machine(path.read_text(encoding="utf-8"))}


CLASSIFICATION = "INLINE = {'osascript': '-e'}\ndef _code(verb):\n    if verb not in INLINE: return ''\n    return INLINE.get(verb, '')\n"


def test_the_command_classification_dictionary_does_not_start_a_process():
    assert not calls_machine(CLASSIFICATION)


@pytest.mark.parametrize("extra", [
    "import subprocess; subprocess.run(['osascript', '-e', 'display dialog'])",
    "import subprocess; subprocess.run(['security', 'find-generic-password'])",
    "from subprocess import run as launch; command = ['osascript']; launch(command)",
    "import subprocess as child; command = list(INLINE); child.run(command)",
    "command = INLINE['osascript']",
    "command = list(INLINE)",
    "command = INLINE.keys()",
    "command = getattr(INLINE, 'keys')()",
    "INLINE.update({'other': '-e'})",
    "alias = INLINE",
    "INLINE = {}",
    "def other(INLINE): return INLINE",
    "INLINE = {'osascript': '-e', 'osascript': '-e'}",
])
def test_real_calls_and_escaping_classification_data_remain_visible(extra):
    assert calls_machine(CLASSIFICATION + "\n" + extra)


@pytest.mark.parametrize("source", [
    "subprocess.run('security find-generic-password -s name', shell=True)",
    "os.system('security add-trusted-cert cert.pem')",
    "os.system('security delete-keychain x')",
    "os.system('security unlock-keychain x')",
    "os.system('security list-keychains')",
    "os.system('security dump-keychain')",
    "os.system('security import bundle.p12')",
    "os.system('security cms -D -i profile')",
    "os.system('security authorizationdb read system.preferences')",
    "subprocess.run(['security', 'unlock-keychain'])",
    "subprocess.run(['osascript', '-e', script])",
])
def test_the_macos_tools_are_found_in_shell_text_and_argument_lists(source):
    assert calls_machine(source)


@pytest.mark.parametrize("source", [
    "UNLOCK_COMMAND = 'poolhouse security unlock'",
    '"""A service reads it only after a person ran ``poolhouse security unlock``."""',
    "HINT = 'see `poolhouse security add` or `poolhouse security list`'",
])
def test_a_message_naming_a_poolhouse_security_command_is_not_a_call(source):
    assert not calls_machine(source)


def test_a_parse_failure_keeps_the_machine_call_visible():
    assert calls_machine(CLASSIFICATION + "\ninvalid !!!")


def test_no_new_osascript_security_or_authorization_call_outside_the_reviewed_list():
    found = sources_that_call()
    assert found - ASKS_FIRST.keys() - NO_PROMPT.keys() == set(), (
        "a new osascript, `security` or macOS authorization call: route it through poolhouse.real_machine.refusal() "
        "(and add it to ASKS_FIRST here) or, if it can show no prompt, list it in NO_PROMPT with the reason")
    assert (ASKS_FIRST.keys() | NO_PROMPT.keys()) - found == set(), "a listed file no longer calls: remove it from the list"


def test_every_file_that_starts_a_prompt_asks_real_machine_first():
    for name in ASKS_FIRST:
        assert "real_machine" in (SRC / name).read_text(encoding="utf-8"), name


def test_the_node_never_touches_the_operating_systems_keystore():
    app = Path(__file__).resolve().parents[1] / "app" / "poolhouse-node"
    crates = (app / "Cargo.toml").read_text(encoding="utf-8")
    assert not re.search(r"keyring|security-framework|keychain|secret-service|libsecret", crates, re.IGNORECASE)
    for source in (app / "src").rglob("*.rs"):
        assert not re.search(r"SecItem|SecKeychain|keyring::|Command::new\(\"(?:security|osascript)\"\)",
                             source.read_text(encoding="utf-8")), source
    assert "--key-stdin" in (app / "src" / "cli.rs").read_text(encoding="utf-8")


NODE_CALL = re.compile(r"osascript|pkexec|administrator privileges|authtrampoline|SecKeychain|SecItem|Authorization(?:Execute|Create)")


def test_the_node_raises_no_operating_system_prompt_anywhere():
    """Nothing waits for a person: no file of the node starts a dialog, an administrator prompt or a keychain call."""
    app = Path(__file__).resolve().parents[1] / "app" / "poolhouse-node" / "src"
    found = {path.relative_to(app).as_posix() for path in app.rglob("*.rs") if not path.name.startswith("tests") and NODE_CALL.search(path.read_text(encoding="utf-8"))}
    assert found == set(), "a place in the node can raise a system prompt: nothing in Poolhouse waits for a person"


@pytest.fixture
def nothing_spawns(monkeypatch):
    """Any process started through `subprocess.run` fails the test: the refusal must come before it."""
    def spawn(argv, *_a, **_k):
        raise AssertionError(f"a test started {argv!r}")

    monkeypatch.setattr("subprocess.run", spawn)


def test_a_signing_certificate_is_never_made_or_read_outside_the_installed_software(nothing_spawns, tmp_path, monkeypatch):
    from poolhouse import node_signing

    signed: list[list[str]] = []
    monkeypatch.setattr(node_signing, "_run", lambda argv: signed.append(argv) or "")
    assert node_signing.sign(tmp_path / "app", "id", lambda _fingerprint: "req", "adhoc-req") == "ad-hoc"
    assert [argv[0] for argv in signed] == ["codesign"] and signed[0][3] == "-"
    with pytest.raises(real_machine.Refused):
        node_signing.certificate_sha1()
