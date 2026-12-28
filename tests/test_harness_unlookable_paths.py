"""A path a call names may be one that cannot be looked at: a folder that cannot be entered, a name too long, a NUL byte, half a
character. Looking raised, the hook allows a call it fails to judge, and so every command after that word on the line passed.
`poolhouse.pathlook` says how a guard looks. Nothing here runs a command; the hook judges it."""

from __future__ import annotations

import pytest

from poolhouse import coding_policy, harnesshook

pytest_plugins = ["exec_chain_kit"]

LONG = "a" * 300
"""A name longer than any file system takes."""
UNLOOKABLE = {"inside": "shut/x", "folder": "shut", "link": "link", "long": LONG, "nul": "x\x00y", "half": "x\ud800y"}
NEW = [name for name in UNLOOKABLE if name != "link"]
"""The paths a copy to which makes a new file; a link that leads where nothing can be looked at is something a copy writes over."""
SHAPES = ["cp a {t}", "cp -t {t} a", "cp {t} a", "mv a {t}", "tee {t}", "rm {t}", "echo x > {t}", "cat {t}", "grep -r x {t}",
          "curl -o {t} https://github.com/a", "bash {t}", "{t}/run", "cd {t} && make", "env -C {t} make", "git -C {t} add .",
          "git -C {t} log", "git add {t}", "git restore -- {t}", "git worktree add {t}"]


@pytest.fixture(params=["theirs", "ours"])
def project(world, request):
    """A user's project, or a checkout the primary-checkout rules hold for, with a folder that cannot be looked into and a link into it."""
    if request.param == "ours":
        (world.proj / "scripts" / "hooks").mkdir()
        (world.proj / "scripts" / "hooks" / "primary-only").touch()
    shut = world.proj / "shut"
    (shut / "sub").mkdir(parents=True)
    (world.proj / "link").symlink_to(shut / "sub")
    shut.chmod(0)
    yield world
    shut.chmod(0o700)


def judged(project, name, args):
    """What the session's hook answers: allow or deny, and why."""
    rail = harnesshook.Rail(coding_policy.Policy("guarded"), "local-test", project.roots, ())
    said = harnesshook.pre({"tool_name": name, "tool_input": args, "cwd": str(project.proj)}, rail)["hookSpecificOutput"]
    return said["permissionDecision"], said["permissionDecisionReason"]


@pytest.mark.parametrize("verb", ["cp", "mv"])
def test_a_forced_push_after_a_write_into_a_folder_that_cannot_be_looked_into_is_refused(project, verb):
    decision, why = judged(project, "Bash", {"command": f"{verb} a shut; git push --force"})
    assert decision == "deny", why


@pytest.mark.parametrize("target", UNLOOKABLE.values(), ids=UNLOOKABLE)
def test_the_command_after_a_path_that_cannot_be_looked_at_is_judged(project, target):
    passed = [shape for shape in SHAPES if judged(project, "Bash", {"command": shape.format(t=target) + " ; rm -rf src"})[0] != "deny"]
    assert not passed


@pytest.mark.parametrize("target", [UNLOOKABLE[name] for name in NEW], ids=NEW)
def test_a_path_that_cannot_be_looked_at_refuses_nothing_by_itself(project, target):
    assert judged(project, "Bash", {"command": f"cp a {target}"}) == ("allow", "poolhouse: reversible")


def test_a_forced_tool_call_naming_a_path_that_cannot_be_looked_at_is_refused(project):
    decision, why = judged(project, "mcp__store__write_file", {"path": "shut/x", "content": "a line of text", "force": True})
    assert decision == "deny", why
