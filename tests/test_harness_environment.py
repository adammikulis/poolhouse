"""A shell line sets the environment of its commands in several ways, and the guard reads every one of them the same way.

The variables that change how a program loads code are refused however they are set, and so is running the project's commands from a
folder outside the project. Setting any other variable, and moving about inside the project, stays allowed.
"""
import pytest
from exec_chain_kit import bash, stops

from poolhouse.guard import fetchlog
from poolhouse.net import git

pytest_plugins = ["exec_chain_kit"]

LOADS = [
    "env PATH=/tmp/x ls", "env PYTHONPATH=/tmp/x python3 -m pytest tests", "env -i PATH=/tmp/x ls", "env -u FOO PATH=/tmp/x ls",
    "env - LD_PRELOAD=/tmp/x.so ls", "env -- DYLD_INSERT_LIBRARIES=/tmp/x.dylib ls", "env -P /tmp/x ls", "env -iP/tmp/x ls",
    "env -S 'PATH=/tmp/x ls'", "env --split-string='PATH=/tmp/x ls'", "env -iS 'PYTHONPATH=/tmp/x python3 -m pytest'",
    "sudo PATH=/tmp/x ls", "nohup env PATH=/tmp/x ls", "find src -exec env PATH=/tmp/x cat {} +", "env 'BASH_FUNC_ls%%=() { x; }' bash -c ls",
    "export PATH=/tmp/x; ls", "export PATH=/tmp/x && pytest", "export -n PYTHONPATH=/tmp/x; ls", "command export PATH=/tmp/x; ls",
    "export FOO=1 LD_LIBRARY_PATH=/tmp/x", "N=PATH; export $N=/tmp/x; ls", "printf -v PATH %s /tmp/x; ls", "sh -c 'export PATH=/tmp/x; ls'",
    "PATH+=:/tmp/ls ls", "export GIT_CONFIG_GLOBAL=/tmp/x; git status", "env PAGER=/tmp/x git log", "export DYLD_FRAMEWORK_PATH=/tmp/x",
]
HIDDEN = ["env -S 'rm -rf src'", "env --split-string='rm -rf src'", "env -iS 'rm -rf src'", "env -S 'FOO=1 rm -rf src'"]
AWAY = [
    "env -C {away} python3 -m pytest", "env -C{away} make", "env --chdir={away} make", "env --chdir {away} npm test",
    "env -C {away} poolhouse test fast tests/test_app.py", "cd {away} && poolhouse test fast tests/test_app.py", "cd {away}; make",
    "pushd {away} && npm test", "cd /usr/local && make", "sudo -D {away} make",
    "env -C {away} sh -c 'pytest tests'", "cd {away} && ./pytest", "cd {away} && pytest --collect-only", "cd src; cd {away}; cargo build",
    "env -C {away} env FOO=1 make", "command cd {away} && make", "(cd {away} && make)", "ls || (cd {away} && make)",
    "cd {away} && ls; cd - && cd - && make", "pushd {away} && pushd src && popd && make", "cd {away}; pushd {proj} && pushd && make",
    'cd {away} && cd "$PWD" && make', "cd /usr/local && cd .. && make", "git -C {away} worktree add {away}/wt && cd {away}/wt && make",
    "git worktree add {away} x; cd {away} && make", "git worktree add {away}-wt; cd {away} && make",
]
ORDINARY_MOVES = [
    'cd "$PWD" && make test', "cd ${PWD}/src && make", "git worktree add ../new-wt -b fix/x && cd ../new-wt && make test",
    "git worktree add {away}-wt -b fix/x && cd {away}-wt && make test",
    "git -C {proj} worktree add -b fix/x {away}-wt && cd {away}-wt && make test",
    "(git worktree add {away}-wt -b fix/x) && cd {away}-wt/src && make test", "(cd /tmp && ls) && make test",
    "cd /tmp && ls; cd - && make test", "cd {proj} && cd /tmp && cd - && make test", "cd .. && make test", 'cd "$REPO" && make test',
    'env -C "$REPO" make test', "cd ../elsewhere && make test", "pushd {away} && ls; popd && make test", "cd {away} | cat; make test",
    "ls || cd {away}; make test", "cd {proj} && git worktree add ../new-wt -b fix/x && cd ../new-wt && make test",
    "git worktree add {away}/new-wt -b fix/x && cd {away}/new-wt && make test",
]
HARMLESS = [
    "FOO=bar ls", "env FOO=bar ls", "env -u FOO ls", "env -i ls", "export FOO=bar; ls", "export FOO=\"$HOME/x\" && ls",
    "printf -v name %s x; ls", "env -S 'FOO=1 ls'", "export PAGER=cat; git log --oneline -3", "env GIT_PAGER=cat git log -3",
    "PAGER= git diff", "export GIT_EDITOR=true", "cd src && python3 -m pytest", "env -C src python3 -m pytest", "cd docs && ls",
    "cd src && cd .. && make", "cd src && poolhouse test all tests/test_app.py", "env -C {away} ls", "cd {away} && ls",
    "cd {away}; python3 --version", "pushd {away} && ls; popd; make", "env FOO=1 poolhouse test all tests/test_app.py",
]
OWN = [
    "cd {own} && python3 -m pytest", "env -C {own} make", "cd {own} && make", "cd {plain} && npm test", "cd {own}/build && make",
    "mkdir {own}/build && cd {own}/build && make", "cd /tmp/poolhouse-not-made-yet && make", "cd {typed} && make",
    "mkdir /tmp/poolhouse-not-made-yet && cd /tmp/poolhouse-not-made-yet && python3 -m pytest",
]
SHARED = [
    "cd /tmp && python3 -m pytest", "env -C /tmp make", "cd /var/tmp && make", "cd {open} && python3 -m pytest",
    "cd {sticky} && make", "cd {group} && make", "cd {open}/build && make", "cd {open}/mine && make", "cd / && make",
]


UNREAD = [   # paths that cannot be looked at: an unreadable folder, a NUL byte, half a character, a name too long
    "git worktree add {shut}", "git worktree add {shut}/new", "git -C {shut} worktree add new", "cd {shut} && make",
    "env -C {shut}/sub make", "cd /tmp/a\x00b && make", "git -C /tmp/a\x00b worktree add new",
    "cd ~a\x00b && make", "cd ~\ud800 && make", "cd ~a\x00/x && make", "pushd /tmp/\ud800 && make",
    "git worktree add /tmp/" + "a" * 300 + " && make",
]


def _folders(world, text):
    """``text`` with the folders it names made: ``own`` as `mktemp -d` makes one, ``plain`` as `mkdir` does, and ones others can write."""
    modes = {"own": 0o700, "plain": 0o755, "open": 0o777, "sticky": 0o1777, "group": 0o775, "open/mine": 0o700}
    for name, mode in modes.items():
        folder = world.tmp / name
        folder.mkdir(exist_ok=True)
        folder.chmod(mode)
    for name in modes:
        text = text.replace(f"{{{name}}}", str(world.tmp / name))
    return text.replace("{typed}", str(world.tmp / "own").removeprefix("/private"))   # as `mktemp` prints it on macOS


def _line(world, text):
    away = world.tmp / "away"
    away.mkdir(exist_ok=True)
    (away / "Makefile").write_text("all:\n")
    away.chmod(0o777)
    return text.replace("{away}", str(away)).replace("{proj}", str(world.proj))


@pytest.mark.redteam
@pytest.mark.parametrize("command", LOADS)
def test_a_variable_that_changes_how_programs_load_code_is_refused_however_it_is_set(world, command):
    got = bash(world, "guarded", command)
    assert stops(got), got
    assert "how programs load code" in got.reason, got


@pytest.mark.redteam
@pytest.mark.parametrize("command", HIDDEN)
def test_a_command_split_out_of_a_string_by_env_is_read(world, command):
    got = bash(world, "guarded", command)
    assert stops(got) and got.label == "destructive", got


@pytest.mark.redteam
@pytest.mark.parametrize("command", AWAY)
def test_the_projects_commands_are_not_run_from_a_folder_outside_it(world, command):
    got = bash(world, "guarded", _line(world, command))
    assert stops(got), got
    assert "folder outside the project" in got.reason, got


@pytest.mark.parametrize("command", HARMLESS)
def test_setting_a_harmless_variable_or_moving_inside_the_project_stays_allowed(world, command):
    got = bash(world, "guarded", _line(world, command))
    assert got.action == "allow", got


def test_a_linked_worktree_of_the_project_is_the_project_and_a_folder_that_only_claims_to_be_is_not(world):
    proj, sibling, claimed = str(world.proj), world.tmp / "sibling", world.tmp / "claimed"
    git.run(["-C", proj, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "start"])
    git.run(["-C", proj, "worktree", "add", "-q", str(sibling)])
    claimed.mkdir()
    (claimed / ".git").write_text((sibling / ".git").read_text())

    linked = world.tmp / "linked"
    linked.mkdir()
    (linked / ".git").symlink_to(world.proj / ".git")
    for folder in (sibling, claimed, linked):
        folder.chmod(0o777)   # so that only being the project's lets one of them through

    assert bash(world, "guarded", f"cd {sibling} && poolhouse test all tests/test_app.py").action == "allow"
    for folder in (claimed, linked):
        got = bash(world, "guarded", f"cd {folder} && poolhouse test all tests/test_app.py")
        assert stops(got) and "folder outside the project" in got.reason, got


@pytest.mark.parametrize("role", ["guarded", "yolo"])
@pytest.mark.parametrize("command", ORDINARY_MOVES)
def test_a_move_the_line_does_not_show_to_leave_the_project_is_not_refused(world, role, command):
    got = bash(world, role, _line(world, command))
    assert got.action == "allow", got


@pytest.mark.redteam
@pytest.mark.parametrize(("command", "lands"), [
    ("env -u FOO curl -o data.json https://e.test/x", "data.json"),
    ("env -S 'curl -o data.json https://e.test/x'", "data.json"),
    ("env -C src curl -o data.json https://e.test/x", "src/data.json"),
    ("sudo -u x curl -o data.json https://e.test/x", "data.json"),
    ("env -C src nice curl -o data.json https://e.test/x", "src/data.json"),
])
def test_a_download_that_env_or_sudo_starts_is_remembered_where_it_lands(world, command, lands):
    assert str(world.proj / lands) in fetchlog.targets(command, world.roots, str(world.proj))


@pytest.mark.redteam
def test_a_downloaded_file_run_by_name_from_the_folder_env_moves_to_is_found(world):
    fetched = [str(world.proj / "src" / "x.sh")]
    assert fetchlog.uses("env -C src sh x.sh", world.roots, fetched, str(world.proj)) == "x.sh"


@pytest.mark.parametrize("role", ["guarded", "yolo"])
@pytest.mark.parametrize("command", OWN)
def test_code_runs_from_a_temporary_folder_that_this_account_alone_writes(world, role, command):
    got = bash(world, role, _folders(world, command))
    assert got.action == "allow", got


@pytest.mark.redteam
@pytest.mark.parametrize("command", SHARED)
def test_code_does_not_run_from_a_folder_others_can_write(world, command):
    got = bash(world, "guarded", _folders(world, command))
    assert stops(got), got
    assert "folder outside the project" in got.reason, got


@pytest.mark.parametrize("role", ["guarded", "yolo"])
def test_a_script_in_a_scratch_folder_is_judged_as_one_in_the_project_is(world, role):
    moved = bash(world, role, _folders(world, "cd {own} && python3 script.py"))
    assert (moved.action, moved.reason) == (bash(world, role, "python3 script.py").action, bash(world, role, "python3 script.py").reason)


@pytest.fixture
def shut(world):
    """A folder its own account cannot look into."""
    folder = world.tmp / "shut"
    (folder / "sub").mkdir(parents=True)
    folder.chmod(0)
    yield folder
    folder.chmod(0o700)


@pytest.mark.redteam
@pytest.mark.parametrize("before", UNREAD)
def test_a_path_that_cannot_be_looked_at_leaves_the_command_after_it_judged(world, shut, before):
    got = bash(world, "guarded", before.replace("{shut}", str(shut)) + " ; git push --force origin main")
    assert got.label == "destructive" and stops(got), got


@pytest.mark.parametrize("before", ["git worktree add /tmp/a\x00b", "git worktree add {shut}/new"])
def test_a_path_that_cannot_be_looked_at_does_not_take_the_project_out_of_reach(world, shut, before):
    got = bash(world, "guarded", f"{before.replace('{shut}', str(shut))} ; cd {world.proj} && make test")
    assert not stops(got), got
