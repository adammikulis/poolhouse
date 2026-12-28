"""The Claude Code hook that reports, as an edit is made, what src/poolhouse already has: the edit goes ahead and the gates decide at merge."""

from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
GUARD = REPO / "scripts" / "hooks" / "claude-edit-guard"
sys.path.insert(0, str(REPO / "scripts"))

from gates.deep_components import LIMIT as COMPONENT_LIMIT  # noqa: E402
from gates.deep_files import (  # noqa: E402
    LIMIT as FILE_LIMIT,
    WARN as FILE_WARN,
    notes as file_notes,
)

BLOCKED, ALLOWED = 2, 0

TALLY = '''"""A module."""


def tally(rows):
    """How often each kind appears."""
    counts = {}
    for row in rows:
        kind = str(row.get("kind") or "")
        if not kind:
            continue
        counts[kind] = counts.get(kind, 0) + 1
    return sorted(counts.items())
'''

RENAMED = '''"""Another module."""


def count_kinds(entries):
    """The same routine under another vocabulary."""
    held = {}
    for one in entries:
        label = str(one.get("kind") or "")
        if not label:
            continue
        held[label] = held.get(label, 0) + 1
    return sorted(held.items())
'''


@pytest.fixture
def tree(tmp_path):
    where = tmp_path / "src" / "poolhouse"
    where.mkdir(parents=True)
    (where / "one.py").write_text(TALLY, encoding="utf-8")
    (where / "two.py").write_text('"""Two."""\n\nfrom __future__ import annotations\n',
                                  encoding="utf-8")
    return tmp_path


def run(given: dict, *, tool: str = "Write", cache: Path, guard: Path = GUARD, **env):
    done = subprocess.run(
        [str(guard)], text=True, capture_output=True,
        env={**os.environ, "POOLHOUSE_GUARD_CACHE": str(cache), **env},
        input=json.dumps({"tool_name": tool, "tool_input": given}))
    assert done.returncode in (BLOCKED, ALLOWED), done.stderr
    said = done.stderr if done.returncode == BLOCKED else done.stdout
    if done.returncode == BLOCKED:
        assert said.startswith("blocked: "), "a refusal has to say what to do instead"
    elif said.startswith("{"):
        output = json.loads(said)["hookSpecificOutput"]
        assert set(output) == {"hookEventName", "additionalContext"}, "a note reaches the agent and decides nothing"
        said = output["additionalContext"]
    return done.returncode, said


def write(tree: Path, name: str, body: str) -> dict:
    return {"file_path": str(tree / "src" / "poolhouse" / name), "content": body}


def edit(tree: Path, name: str, added: str) -> dict:
    return {"file_path": str(tree / "src" / "poolhouse" / name),
            "old_string": "from __future__ import annotations",
            "new_string": "from __future__ import annotations\n\n" + added}


def test_a_body_the_tree_already_holds_is_reported(tree, tmp_path):
    code, said = run(write(tree, "three.py", RENAMED), cache=tmp_path / "cache")
    assert code == ALLOWED
    assert "`count_kinds` has the same body as `tally`" in said
    assert "src/poolhouse/one.py:4" in said


def test_the_same_body_arriving_through_multiedit_is_reported(tree, tmp_path):
    given = {"file_path": str(tree / "src" / "poolhouse" / "two.py"),
             "edits": [{"old_string": "from __future__ import annotations",
                        "new_string": "from __future__ import annotations\n\n" + RENAMED}]}
    code, said = run(given, tool="MultiEdit", cache=tmp_path / "cache")
    assert code == ALLOWED
    assert "src/poolhouse/one.py" in said


def test_editing_a_function_that_is_already_there_is_not_a_duplicate(tree, tmp_path):
    """Rewriting one line of `tally` must not report `tally` against itself."""
    given = {"file_path": str(tree / "src" / "poolhouse" / "one.py"),
             "old_string": '"""How often each kind appears."""',
             "new_string": '"""How often each kind is named."""'}
    assert run(given, tool="Edit", cache=tmp_path / "cache")[0] == ALLOWED


@pytest.mark.parametrize("added, expected", [
    ("def fetch(url):\n    with urllib.request.urlopen(url) as r:\n        return r.read()",
     "poolhouse.http.request_json"),
    ("def live():\n    return list(psutil.process_iter(['pid']))",
     "poolhouse.serve.process"),
    ("def save(path, obj):\n    tmp = path.with_suffix('.json.tmp')\n"
     "    tmp.write_text(json.dumps(obj))\n    os.replace(tmp, path)",
     "poolhouse.files.write_json"),
    ("HOME = Path('~/.poolhouse/two').expanduser()", "~/.poolhouse"),
    ('def notes(a):\n    """One.\n' + "\n".join(f"    line {i}" for i in range(14))
     + '\n    """\n    return a', "docstring"),
    ("def wide(a, b, c, d, e, f, g, h, i):\n    return a", "9 parameters"),
])
def test_the_routines_that_have_an_owner_are_reported(tree, tmp_path, added, expected):
    code, said = run(edit(tree, "two.py", added), tool="Edit", cache=tmp_path / "cache")
    assert code == ALLOWED
    assert expected in said


@pytest.mark.parametrize("added, expected", [
    ("def tally(rows, seen):\n    out = []\n    for row in rows:\n"
     "        out.append(str(row))\n    return out", "already exists at"),
    ("def command():\n    parser = argparse.ArgumentParser()\n"
     "    parser.add_argument('x')\n    return parser.parse_args()", "ArgumentParser"),
])
def test_the_advisory_rules_speak_but_let_the_edit_through(tree, tmp_path, added, expected):
    code, said = run(edit(tree, "two.py", added), tool="Edit", cache=tmp_path / "cache")
    assert code == ALLOWED
    assert expected in said


def test_ordinary_new_code_is_written_without_a_word(tree, tmp_path):
    code, said = run(write(tree, "three.py", '"""Three."""\n\n\n'
                           'def shout(word: str) -> str:\n    return str(word).upper()\n'),
                     cache=tmp_path / "cache")
    assert (code, said) == (ALLOWED, "")


@pytest.mark.parametrize("name", ["notes.md", "test_one.py"])
def test_only_library_modules_are_guarded(tree, tmp_path, name):
    assert run(write(tree, name, RENAMED), cache=tmp_path / "cache")[0] == ALLOWED


def test_a_file_outside_src_poolhouse_is_left_alone(tree, tmp_path):
    given = {"file_path": str(tree / "elsewhere.py"), "content": RENAMED}
    assert run(given, cache=tmp_path / "cache")[0] == ALLOWED


def test_the_guard_can_be_switched_off_for_a_session(tree, tmp_path):
    assert run(write(tree, "three.py", RENAMED), cache=tmp_path / "cache",
               POOLHOUSE_GUARD="off")[0] == ALLOWED


def test_a_corrupt_index_is_rebuilt_rather_than_believed(tree, tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    for stale in ("index.json",):
        (cache / stale).write_text("{not json", encoding="utf-8")
    assert "has the same body" in run(write(tree, "three.py", RENAMED), cache=cache)[1]
    kept = list(cache.glob("*.jsonl"))
    assert kept
    for held in kept:
        held.write_text("{not json\n[1]\n{}\n{\"cut", encoding="utf-8")
    assert "has the same body" in run(write(tree, "three.py", RENAMED), cache=cache)[1]
    assert "has the same body" in run(write(tree, "three.py", RENAMED), cache=cache)[1]


def test_a_guard_that_cannot_run_does_not_stop_the_work(tree, tmp_path):
    """The detector is missing beside this copy; a broken guard must not block every edit."""
    alone = tmp_path / "elsewhere" / "hooks"
    alone.mkdir(parents=True)
    shutil.copy2(GUARD, alone / GUARD.name)
    shutil.copy2(GUARD.parent / "rules_loader.py", alone / "rules_loader.py")
    code, said = run(write(tree, "three.py", RENAMED), cache=tmp_path / "cache",
                     guard=alone / GUARD.name)
    assert code == ALLOWED
    assert "claude-edit-guard did not run" in said


def test_a_guard_that_cannot_run_says_so_where_the_agent_reads_it(tree, tmp_path):
    alone = tmp_path / "elsewhere" / "hooks"
    alone.mkdir(parents=True)
    shutil.copy2(GUARD, alone / GUARD.name)
    shutil.copy2(GUARD.parent / "rules_loader.py", alone / "rules_loader.py")
    done = subprocess.run([str(alone / GUARD.name)], text=True, capture_output=True,
                          env={**os.environ, "POOLHOUSE_GUARD_CACHE": str(tmp_path / "cache")},
                          input=json.dumps({"tool_name": "Write", "tool_input": write(tree, "three.py", RENAMED)}))
    said = json.loads(done.stdout)["hookSpecificOutput"]
    assert done.returncode == ALLOWED and "claude-edit-guard did not run" in said["additionalContext"]


def test_what_was_found_before_a_check_broke_is_still_reported(tree, tmp_path):
    """The duplicate detector is missing beside this copy, after the line limit has been read and counted."""
    copy = tmp_path / "copy"
    shutil.copytree(REPO / "scripts" / "hooks", copy / "hooks")
    shutil.copytree(REPO / "scripts" / "gates", copy / "gates", ignore=shutil.ignore_patterns("duplicates.py", "__pycache__"))
    code, said = run(write(tree, "long.py", lines(FILE_LIMIT + 1)), cache=tmp_path / "cache", guard=copy / "hooks" / GUARD.name)
    assert code == ALLOWED
    assert f"the limit is {FILE_LIMIT}" in said and "claude-edit-guard did not run" in said


def checkout(where: Path, branch: str) -> Path:
    (where / "scripts" / "hooks").mkdir(parents=True)
    (where / "src" / "poolhouse").mkdir(parents=True)
    (where / "scripts" / "hooks" / "primary-only").write_text("x\n")
    (where / "src" / "poolhouse" / "one.py").write_text("x = 1\n")
    subprocess.run(["git", "init", "-q", "-b", branch], cwd=where, check=True)
    return where


def test_a_file_of_a_checkout_on_main_is_written_since_its_commit_is_what_is_refused(tmp_path):
    held = checkout(tmp_path / "held", "main")
    code, said = run({"file_path": str(held / "src" / "poolhouse" / "one.py"), "content": "x = 2\n"}, cache=tmp_path / "cache")
    assert code == ALLOWED, said


@pytest.mark.redteam
def test_a_link_into_a_git_folder_does_not_take_a_write(tmp_path):
    held, working = checkout(tmp_path / "held", "main"), checkout(tmp_path / "working", "dev")
    (working / "src" / "poolhouse" / "link").symlink_to(held / ".git" / "config")
    code, said = run({"file_path": str(working / "src" / "poolhouse" / "link"), "content": "x\n"}, cache=tmp_path / "cache")
    assert code == BLOCKED and "decides what runs" in said and "pull request" in said, (code, said)


def test_only_the_writing_tools_are_guarded(tree, tmp_path):
    done = subprocess.run(
        [str(GUARD)], text=True, capture_output=True,
        env={**os.environ, "POOLHOUSE_GUARD_CACHE": str(tmp_path / "cache")},
        input=json.dumps({"tool_name": "Read",
                          "tool_input": write(tree, "three.py", RENAMED)}))
    assert done.returncode == ALLOWED


def test_a_malformed_event_is_not_an_edit_to_refuse(tmp_path):
    done = subprocess.run([str(GUARD)], text=True, capture_output=True,
                          env={**os.environ, "POOLHOUSE_GUARD_CACHE": str(tmp_path / "cache")},
                          input="not json at all")
    assert done.returncode == ALLOWED


def lines(count: int) -> str:
    """A module of exactly that many lines and no routines."""
    return "\n".join(f"x{i} = {i}" for i in range(count)) + "\n"


def test_a_write_that_crosses_the_line_limit_is_reported(tree, tmp_path):
    code, said = run(write(tree, "long.py", lines(FILE_LIMIT + 1)), cache=tmp_path / "cache")
    assert code == ALLOWED
    assert "src/poolhouse/long.py" in said
    assert f"{FILE_LIMIT + 1} lines" in said and f"the limit is {FILE_LIMIT}" in said
    assert "scripts/budgets --show deep-files" in said


@pytest.mark.parametrize("name,head", [("tests/test_long.py", ""), ("scripts/long.py", ""),
                                       ("scripts/long-tool", "#!/usr/bin/env python3\n"),
                                       ("app/node/src/long.rs", "")])
def test_a_long_write_outside_the_library_is_reported(tree, tmp_path, name, head):
    given = {"file_path": str(tree / name), "content": head + lines(FILE_LIMIT + 1)}
    code, said = run(given, cache=tmp_path / "cache")
    assert code == ALLOWED and name in said and f"the limit is {FILE_LIMIT}" in said


def test_a_long_generated_write_is_not_reported(tree, tmp_path):
    made = tree / "app" / "poolhouse-node" / "src" / "contract.rs"
    given = {"file_path": str(made), "content": "// Generated by scripts/generate_node_contract.py.\n" + lines(FILE_LIMIT + 1)}
    code, said = run(given, cache=tmp_path / "cache")
    assert code == ALLOWED and "the limit is" not in said
    given["file_path"] = str(tree / "app" / "made.rs")
    assert f"the limit is {FILE_LIMIT}" in run(given, cache=tmp_path / "cache")[1]


def test_a_file_at_exactly_the_limit_is_written(tree, tmp_path):
    code, said = run(write(tree, "exact.py", lines(FILE_LIMIT)), cache=tmp_path / "cache")
    assert code == ALLOWED and f"the limit is {FILE_LIMIT}." in said and "over the line limit" not in said


def test_a_write_past_the_warning_line_is_warned_of(tree, tmp_path):
    code, said = run(write(tree, "near.py", lines(FILE_WARN + 1)), cache=tmp_path / "cache")
    assert code == ALLOWED and f"over {FILE_WARN} is a warning" in said


def test_files_past_the_warning_line_are_noted_and_those_over_the_limit_are_not(tmp_path):
    held = tmp_path / "src" / "poolhouse"
    held.mkdir(parents=True)
    for name, count in (("small", FILE_WARN), ("near", FILE_WARN + 1), ("over", FILE_LIMIT + 1)):
        (held / f"{name}.py").write_text(lines(count), encoding="utf-8")
    said = "\n".join(file_notes(tmp_path))
    assert "near.py" in said and "small.py" not in said and "over.py" not in said


def test_a_write_that_lengthens_a_file_already_over_the_limit_is_reported(tree, tmp_path):
    where = tree / "src" / "poolhouse" / "deep.py"
    where.write_text(lines(FILE_LIMIT + 500), encoding="utf-8")
    code, said = run(write(tree, "deep.py", lines(FILE_LIMIT + 501)),
                     cache=tmp_path / "cache")
    assert code == ALLOWED
    assert f"is {FILE_LIMIT + 500} lines and this write leaves it {FILE_LIMIT + 501}" in said


def test_a_write_that_shortens_a_file_over_the_limit_is_allowed(tree, tmp_path):
    where = tree / "src" / "poolhouse" / "deep.py"
    where.write_text(lines(FILE_LIMIT + 500), encoding="utf-8")
    assert run(write(tree, "deep.py", lines(FILE_LIMIT + 100)),
               cache=tmp_path / "cache") == (ALLOWED, "")


def test_deleting_lines_is_always_allowed(tree, tmp_path):
    where = tree / "src" / "poolhouse" / "deep.py"
    where.write_text(lines(FILE_LIMIT + 500), encoding="utf-8")
    for left in (FILE_LIMIT + 499, FILE_LIMIT, 10):
        assert run(write(tree, "deep.py", lines(left)),
                   cache=tmp_path / "cache") == (ALLOWED, "")


def test_a_component_is_reported_at_its_own_limit(tree, tmp_path):
    web = tree / "src" / "poolhouse" / "web"
    web.mkdir()
    given = {"file_path": str(web / "screen.html"), "content": lines(COMPONENT_LIMIT + 1)}
    code, said = run(given, cache=tmp_path / "cache")
    assert code == ALLOWED
    assert f"the limit is {COMPONENT_LIMIT}" in said
    assert "scripts/budgets --show deep-components" in said
    given["content"] = lines(COMPONENT_LIMIT)
    assert run(given, cache=tmp_path / "cache") == (ALLOWED, "")


def test_an_edit_that_grows_an_over_limit_file_is_reported(tree, tmp_path):
    where = tree / "src" / "poolhouse" / "deep.py"
    where.write_text("from __future__ import annotations\n" + lines(FILE_LIMIT + 500),
                     encoding="utf-8")
    code, said = run(edit(tree, "deep.py", "added = 1\n"), tool="Edit",
                     cache=tmp_path / "cache")
    assert code == ALLOWED
    assert f"the limit is {FILE_LIMIT}" in said


def counted(tree: Path, given: dict, cache: Path, monkeypatch) -> tuple[list[str], str]:
    """The tree's modules one run of the guard parsed, once per parse, and what it found."""
    loader = importlib.machinery.SourceFileLoader("_poolhouse_counted_edit_guard", str(GUARD))
    guard = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(guard)
    held = {path.read_text(encoding="utf-8"): path.name for path in (tree / "src").rglob("*.py")}
    parsed: list[str] = []
    real = ast.parse

    def parse(source, *args, **kwargs):
        text = source.decode() if isinstance(source, bytes) else source
        if text in held:
            parsed.append(held[text])
        return real(source, *args, **kwargs)

    findings: list[str] = []
    with monkeypatch.context() as patch:
        patch.setattr(ast, "parse", parse)
        patch.setenv("POOLHOUSE_GUARD_CACHE", str(cache))
        guard.check("Write", given, findings)
    return parsed, "\n".join(findings)


def many(tree: Path, count: int = 12) -> set[str]:
    """Adds modules to the tree and returns every module name in it."""
    for i in range(count):
        (tree / "src" / "poolhouse" / f"m{i}.py").write_text(
            f"def f{i}(a):\n    b = a + {i}\n    return b\n", encoding="utf-8")
    return {path.name for path in (tree / "src").rglob("*.py")}


def test_only_a_file_whose_content_changed_is_parsed_again(tree, tmp_path, monkeypatch):
    names, cache, src = many(tree), tmp_path / "cache", tree / "src" / "poolhouse"
    given = write(tree, "three.py", RENAMED)
    parsed, said = counted(tree, given, cache, monkeypatch)
    assert set(parsed) == names and "src/poolhouse/one.py:4" in said
    (index,) = cache.glob("*.jsonl")
    before = index.read_bytes()
    (src / "m3.py").write_text("def other(a):\n    return a\n", encoding="utf-8")
    parsed, said = counted(tree, given, cache, monkeypatch)
    assert set(parsed) == {"m3.py"} and len(parsed) <= 2
    assert "src/poolhouse/one.py:4" in said
    after = index.read_bytes()
    assert after.startswith(before) and after[len(before):].count(b"\n") == 1, "one file's rows are written"
    os.utime(src / "m4.py", ns=(1, 1))
    assert counted(tree, given, cache, monkeypatch)[0] == []
    (src / "one.py").rename(src / "moved.py")
    assert "src/poolhouse/moved.py:4" in counted(tree, given, cache, monkeypatch)[1]
    (src / "moved.py").unlink()
    assert "same body" not in counted(tree, given, cache, monkeypatch)[1]


def test_another_checkout_does_not_parse_what_one_already_has(tree, tmp_path, monkeypatch):
    many(tree)
    cache, second = tmp_path / "cache", tmp_path / "second"
    counted(tree, write(tree, "three.py", RENAMED), cache, monkeypatch)
    shutil.copytree(tree / "src", second / "src")
    (second / "src" / "poolhouse" / "m5.py").write_text("def new(a):\n    return a\n", encoding="utf-8")
    parsed, said = counted(second, write(second, "three.py", RENAMED), cache, monkeypatch)
    assert set(parsed) == {"m5.py"} and "src/poolhouse/one.py:4" in said


def test_an_edit_that_touches_no_routine_indexes_nothing(tree, tmp_path, monkeypatch):
    many(tree)
    parsed, said = counted(tree, write(tree, "three.py", "ADDED = 1\n"), tmp_path / "cache", monkeypatch)
    assert (parsed, said) == ([], "") and not (tmp_path / "cache").exists()


def test_the_index_of_a_checkout_nobody_edits_is_deleted(tree, tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    old, recent = cache / "0123.json", cache / "4567.jsonl"
    for held in (old, recent):
        held.write_text("{}\n", encoding="utf-8")
    os.utime(old, ns=(1, 1))
    run(write(tree, "three.py", RENAMED), cache=cache)
    assert not old.exists() and recent.exists()
