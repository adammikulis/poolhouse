"""The command a harness shell is about to run is read out of the wrapper each platform's Claude Code writes around it."""

import pytest

from poolhouse import shellcalls

COMMAND = "git log --grep 'a && b' | head -2"
QUOTED = COMMAND.replace("'", "'\\''")
LEAD = "source /c/Users/x/.claude/shell-snapshots/s.sh 2>/dev/null || true && "
RECORD = "pwd -P >| /c/Users/x/AppData/Local/Temp/claude-1a2b-cwd"
GIT_BASH = (LEAD + "{ eval '" + QUOTED + "' < /dev/null; } && { case ${PWD-} in /?|/?/*|//*) false;; esac && "
            "pwd -PW 2>/dev/null >| /c/Users/x/AppData/Local/Temp/claude-1a2b-cwd || " + RECORD + "; }")
PLAIN = LEAD + "eval '" + QUOTED + "' < /dev/null && " + RECORD


@pytest.mark.parametrize("shell_text", [GIT_BASH, PLAIN], ids=["git-bash", "plain"])
def test_the_command_is_recognised_inside_the_wrapper(shell_text):
    assert shellcalls.digest(COMMAND) in shellcalls.asked_for(shell_text)
