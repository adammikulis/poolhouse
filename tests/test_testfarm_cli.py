"""poolhouse test init, check and list as a person runs them."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from testfarm_project import SHELL_CONFIG, project, shell_project

from poolhouse import testentry
from poolhouse.testfarm import cli
from poolhouse.testfarm.core import project as project_core
from poolhouse.testfarm.model import parse

ROOT = Path(__file__).resolve().parents[1]
COMMANDS = {"init": cli.init, "check": cli.check, "list": cli.listing}


def run(word, *args, capsys):
    """The handler `poolhouse test WORD [--root DIR] [SELECTOR...] [--json]` calls, with the arguments that command line parses to."""
    given = list(args)
    root = given.pop(given.index("--root") + 1) if "--root" in given else "."
    given = [a for a in given if a != "--root"]
    status = COMMANDS[word](argparse.Namespace(root=root, json="--json" in given, select=[a for a in given if a != "--json"]))
    captured = capsys.readouterr()
    return status, captured.out, captured.err


def test_init_writes_a_file_to_fill_in_and_never_overwrites_one(tmp_path, capsys):
    root = project(tmp_path, None)
    status, out, _ = run("init", "--root", str(root), capsys=capsys)
    written = (root / "testfarm.toml").read_text()
    assert status == 0 and "schema = 1" in written and "poolhouse test check" in out
    (root / "testfarm.toml").write_text("schema = 1\n# mine\n")
    status, _, err = run("init", "--root", str(root), capsys=capsys)
    assert status == 4 and "is left as it is" in err and (root / "testfarm.toml").read_text() == "schema = 1\n# mine\n"


def test_the_file_init_writes_is_valid_and_check_names_what_is_missing_from_the_project(tmp_path, capsys):
    root = project(tmp_path, None)
    run("init", "--root", str(root), capsys=capsys)
    status, out, err = run("check", "--root", str(root), capsys=capsys)
    assert status == 4 and "LIST exited with status" in err and "units" not in out


def test_list_prints_units_narrowed_by_selectors_and_as_json(tmp_path, capsys):
    root = shell_project(tmp_path, SHELL_CONFIG + '\n[set.first]\nids = ["tests/t_parse.sh"]\n', tests=("parse", "render", "emit"))
    _, out, _ = run("list", "--root", str(root), capsys=capsys)
    assert out.splitlines() == ["tests/t_emit.sh", "tests/t_parse.sh", "tests/t_render.sh"]
    _, out, _ = run("list", "--root", str(root), "@first", capsys=capsys)
    assert out.splitlines() == ["tests/t_parse.sh"]
    _, out, _ = run("list", "--root", str(root), "tests/t_r*", "--json", capsys=capsys)
    assert [unit["name"] for unit in json.loads(out)] == ["tests/t_render.sh"]
    status, _, err = run("list", "--root", str(root), "nothing", capsys=capsys)
    assert status == 4 and "matches no unit" in err


def test_the_command_runs_a_project_with_no_runner_and_its_help_names_the_commands(tmp_path):
    root = shell_project(tmp_path)
    env = testentry.environment(ROOT)
    help_text = subprocess.run(testentry.command("--help"), cwd=tmp_path, env=env, capture_output=True, text=True, timeout=300)
    assert help_text.returncode == 0 and all(word in help_text.stdout for word in ("init", "check", "list", "devices", "stop"))
    done = subprocess.run(testentry.command("check", "--root", str(root)), cwd=tmp_path, env=env, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0 and "units: 2 from 2 ids" in done.stdout, done.stderr


def test_the_root_is_the_first_directory_up_with_a_file_or_a_git_entry_and_the_walk_stops_there(tmp_path, capsys):
    root = shell_project(tmp_path)
    deep = root / "tests" / "nested"
    deep.mkdir()
    assert project_core.find_root(deep) == root.resolve()
    status, out, _ = run("check", "--root", str(deep), capsys=capsys)
    assert status == 0 and "units: 2 from 2 ids" in out
    repo = tmp_path / "other"
    (repo / ".git").mkdir(parents=True)
    below = repo / "app" / "src"
    below.mkdir(parents=True)
    assert project_core.find_root(below) == repo.resolve()
    status, _, err = run("check", "--root", str(below), capsys=capsys)
    assert status == 4 and "poolhouse test init" in err
    (repo / "testfarm.toml").write_text("schema = 1\n")
    assert project_core.find_root(below) == repo.resolve()
    (repo / "app" / ".git").mkdir()
    assert project_core.find_root(below) == (repo / "app").resolve(), "the walk stops at the nearer .git and never climbs into the parent"


def test_init_refuses_a_dangling_link_without_creating_its_target(tmp_path, capsys):
    root = project(tmp_path, None)
    target = tmp_path / "outside.toml"
    (root / "testfarm.toml").symlink_to(target)
    status, _, err = run("init", "--root", str(root), capsys=capsys)
    assert status == 4 and "is left as it is" in err
    assert not target.exists() and (root / "testfarm.toml").is_symlink()


def test_check_report_keeps_project_names_and_paths_on_one_plain_line(tmp_path):
    root = project(tmp_path / "path\nPASS claimed\x1b[31m", None)
    config = parse(b'schema = 1\n[project]\nname = "project\\nPASS claimed\\u001b[31m"\n[[unit]]\nname = "check"\nrun = ["sh", "check.sh"]\ntimeout = 1\n')
    lines = project_core.report(root, config, project_core.Listed((), 0, 0), root / "state")
    assert all("\n" not in line and "\r" not in line and "\x1b" not in line for line in lines)
    assert any("PASS claimed" in line for line in lines), "the name remains visible as data"
    assert len("\n".join(lines).splitlines()) == len(lines)
