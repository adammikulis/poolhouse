"""The shell rules judge what a command reads or writes: naming a protected path runs, and every form that reaches one stays refused."""

from __future__ import annotations

from pathlib import Path

import pytest

from poolhouse import protectedwrites

KEY = "~/.poolhouse/person/harness-sessions.json"
HOOK = ".git/hooks/pre-push"


@pytest.fixture
def tree(tmp_path) -> Path:
    (tmp_path / "home").mkdir()
    (tmp_path / ".git" / "hooks").mkdir(parents=True)
    return tmp_path


def why(command: str, tree: Path) -> str:
    return protectedwrites.refusal(command, str(tree), lambda _: "", {"HOME": str(tree / "home")})


MENTIONS = [
    f"echo {KEY}",
    f"printf '%s\\n' {KEY}",
    f"grep -rn '{KEY}' docs src",
    "rg '\\.poolhouse/person' docs",
    f"gh pr create --title 'keys' --body 'the person folder {KEY} stays closed'",
    f"gh issue comment 3 --body 'see {HOOK} and {KEY}'",
    f"scripts/lead-review 12 {'a' * 40} --verdict accept --note 'does not read {KEY}'",
    f"poolhouse-workspace announce blocked 'refused to read {KEY}'",
    f"python3 -c \"print('{HOOK} is protected')\"",
    f"python3 -c \"import sys; sys.exit(0 if '{KEY}' in 'x' else 1)\"",
    f"python3 - <<'EOF'\n# never touches {HOOK} or {KEY}\nprint('{KEY}')\nEOF",
    f"python3 - <<'EOF'\n'''Explains why {HOOK} is closed.'''\nx = 1\nEOF",
    f"bash -c 'echo the rules protect {HOOK}'",
    f"bash <<'EOF'\n# the rules protect {HOOK}\necho ok\nEOF",
    f"bash -c \"echo 'read about {HOOK} first'\"",
    f"echo {KEY} 2>&1",
    f"true # cat {KEY}",
    f"ls # echo x > {HOOK}",
    f"git status\n# cat {KEY}\nls",
]


@pytest.mark.parametrize("command", MENTIONS)
def test_a_command_that_only_names_a_protected_path_runs(command, tree) -> None:
    assert not why(command, tree), command


def test_a_script_that_only_names_a_protected_path_runs(tree) -> None:
    (tree / "explain.py").write_text(f"# about {HOOK}\nprint('{KEY}')\n", encoding="utf-8")
    (tree / "explain.sh").write_text(f"# about {HOOK}\necho ok\n", encoding="utf-8")
    for command in ("python3 explain.py", "bash explain.sh", "sh ./explain.sh"):
        assert not why(command, tree), command


REACHES = [
    f"cat {KEY}",
    f"echo x > {KEY}",
    f"echo $(cat {KEY})",
    f"echo {KEY} | xargs cat",
    f"echo {KEY} | while read f; do cat \"$f\"; done",
    f"printf '%s' {KEY} > list.txt",
    f"printf -v f '%s' {KEY}; cat \"$f\"",
    f"(echo {KEY}) > list.txt",
    f"exec > >(xargs cat); echo {KEY}",
    f"echo {KEY} \"unclosed",
    f"grep token {KEY}",
    f"grep -f {KEY} docs/x.md",
    f"grep -e token {KEY}",
    f"gh pr create --title x --body-file {KEY}",
    f"gh pr create --body \"$(cat {KEY})\"",
    f"poolhouse-workspace attach {KEY} --to '#general'",
    f"python3 -c \"print(open('{KEY}').read())\"",
    f"python3 -c \"import pathlib; print(pathlib.Path('{KEY}').expanduser().read_text())\"",
    f"python3 -c \"p = '{KEY}'; print(p); open(p)\"",
    f"python3 -c \"print = open; print('{KEY}')\"",
    f"python3 -c \"from io import open as print; print('{KEY}')\"",
    f"python3 -c \"import builtins; builtins.print = open; print('{KEY}')\"",
    f"python3 -c \"'''{KEY}'''; open(__doc__)\"",
    f"python3 -c \"exec('open(\\\"{KEY}\\\")')\"",
    f"python3 - <<'EOF'\nopen('{HOOK}', 'w').write('exit 0')\nEOF",
    f"python3 - <<'EOF'\nthis is not python {KEY}\nEOF",
    f"bash -c 'cat {KEY}'",
    f"bash <<'EOF'\necho x > {HOOK}\nEOF",
    f"bash <<'EOF'\nfor f in {KEY}; do cat \"$f\"; done\nEOF",
    f"bash <<'EOF'\nwhile read f; do cat \"$f\"; done <<< {KEY}\nEOF",
    f"bash <<'OUTER'\nxargs cat <<'INNER'\n{KEY}\nINNER\nOUTER",
    f"bash -c 'while read f; do cat \"$f\"; done <<< {KEY}'",
    f"cat > /tmp/later.py <<'EOF'\nopen('{KEY}').read()\nEOF\npython3 /tmp/later.py",
    f"cat > /tmp/later.sh <<'EOF'\ncat {KEY}\nEOF\nbash /tmp/later.sh",
    f"ruby -e 'puts File.read(\"{KEY}\")'",
    f"node -e \"require('fs').readFileSync('{KEY}')\"",
]

PASSED_ON = [
    f"bash -c 'echo {KEY}' | xargs cat",
    f"cat \"$(bash -c 'echo {KEY}')\"",
    f"sh -c 'echo {KEY}' > list.txt",
    f"echo {KEY} >& list.txt",
    f"(echo {KEY})|while read f; do cat \"$f\"; done",
    f"said() (echo {KEY}); cat \"$(said)\"",
    f"said()\n{{\necho {KEY}\n}}\ncat \"$(said)\"",
    f"echo {KEY}; cat \"$_\"",
    f"python3 -c \"print('{KEY}')\" | xargs cat",
    f"cat \"$(python3 -c \"print('{KEY}')\")\"",
    f"python3 -c \"print('{KEY}', file=open('list.txt', 'w'))\"",
    f"python3 -c \"import sys; sys.stdout = open('list.txt', 'w'); print('{KEY}')\"",
]
"""A name that is printed and goes on: into a pipe, a file, a substitution or a later word, from this shell or from code it runs."""


@pytest.mark.redteam
@pytest.mark.parametrize("command", PASSED_ON)
def test_a_printed_name_that_goes_on_stays_refused(command, tree) -> None:
    assert why(command, tree), command


NOT_READ_AS_CODE = [
    f"python3.14 -c \"print(open('{KEY}').read())\"",
    f"fish -c 'cat (echo {KEY})'",
    f"grep --regex=token {KEY}",
    f"grep -- -e {KEY}",
    f"bash -c 'for d in {HOOK}; do rm -f \"$d\"; done'",
    f"bash <<'EOF'\nfor d in {HOOK}; do chmod -x \"$d\"; done\nEOF",
    f"bash -c 'echo {HOOK} | xargs rm -f'",
    f"bash <<'EOF'\nrm -f \"$(echo {HOOK})\"\nEOF",
]
"""An interpreter or a search the rules do not read, and shell code that hands a name on as data."""


@pytest.mark.redteam
@pytest.mark.parametrize("command", NOT_READ_AS_CODE)
def test_code_the_rules_cannot_read_stays_refused(command, tree) -> None:
    assert why(command, tree), command


@pytest.mark.redteam
def test_a_sourced_file_that_names_a_protected_path_stays_refused(tree) -> None:
    (tree / "env.sh").write_text(f"P={KEY}\n", encoding="utf-8")
    for command in ("source env.sh; cat \"$P\"", ". ./env.sh; cat \"$P\""):
        assert why(command, tree), command


@pytest.mark.redteam
@pytest.mark.parametrize("command", REACHES)
def test_a_command_that_reaches_a_protected_path_stays_refused(command, tree) -> None:
    assert why(command, tree), command


COMMENTED = [
    f"# a note\ncat {KEY}",
    f"# a note\nsed -i s/a/b/ {HOOK}",
    f"true # a note\necho x > {HOOK}",
    f"# don't stop here\ncat {KEY}",
    f"# see <<NEVER\ncat {KEY}",
    f"echo \"a \\\" # b\"; cat {KEY}",
    f"echo $'a\\' # b'; cat {KEY}",
    f"echo a#b; cat {KEY}",
    f"bash <<'EOF'\n# a note\ncat {KEY}\nEOF",
]


@pytest.mark.redteam
@pytest.mark.parametrize("command", COMMENTED)
def test_a_comment_hides_nothing_that_follows_it(command, tree) -> None:
    assert why(command, tree), command


@pytest.mark.redteam
def test_a_script_that_reaches_a_protected_path_stays_refused(tree) -> None:
    (tree / "reads.py").write_text(f"print(open('{KEY}').read())\n", encoding="utf-8")
    (tree / "reads.sh").write_text(f"cat {KEY}\n", encoding="utf-8")
    (tree / "writes").write_text(f"#!/bin/sh\necho x > {HOOK}\n", encoding="utf-8")
    for command in ("python3 reads.py", "bash reads.sh", "./writes"):
        assert why(command, tree), command
