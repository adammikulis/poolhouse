"""Nonblocking workspace calls and redacted warnings for Claude notification hooks.

Every hook imports this module, some on each prompt or tool call, so it loads only the standard library: the board client and
the secret scanner take hundreds of modules (seconds on a busy machine), and each function that needs one imports it itself.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import stat
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src'))


def redacted(reason: object) -> str:
    """``reason`` on one line with the secrets of the environment and any token in it removed."""
    from poolhouse.guard.secrets import env_secrets, redact
    text, _ = redact(str(reason), env_secrets(os.environ))
    return ' '.join(text.split())


def warning(stage: str, reason: object) -> None:
    print(f'workspace {stage}: {redacted(reason)[:1000]}', file=sys.stderr)


def event(stage: str) -> dict | None:
    """The event on the input, without its long members (`hook_input`); None, with a warning, when it holds none."""
    try:
        import hook_input
        return hook_input.read(sys.stdin)
    except (ImportError, ValueError, OSError) as error:
        warning(stage, error)
        return None


def attempt(command: list[str], stage: str, *, environment: dict | None = None, timeout: float = 30):
    """The finished process of ``command`` whatever its exit status; None (with a warning) when it could not run."""
    try:
        return subprocess.run(command, capture_output=True, text=True, check=False, timeout=timeout, env=environment)
    except (OSError, subprocess.TimeoutExpired) as error:
        warning(stage, error)
        return None


def run(command: list[str], stage: str, *, environment: dict | None = None, timeout: float = 30):
    done = attempt(command, stage, environment=environment, timeout=timeout)
    if done is None:
        return None
    if done.returncode:
        warning(stage, f'command exited {done.returncode}: {done.stderr or done.stdout or "no diagnostic returned"}')
        return None
    return done


def primary_checkout(source: Path) -> Path:
    """The primary checkout of the repository holding `source`, read from its .git file without running git."""
    link = source / '.git'
    try:
        text = link.read_text().strip() if link.is_file() else ''
    except (OSError, ValueError):
        return source
    if text.startswith('gitdir:'):
        gitdir = Path(text.split(':', 1)[1].strip())
        if gitdir.parent.name == 'worktrees':
            return gitdir.parent.parent.parent
    return source


def refresh_runtime(stage: str, checkout: Path | None = None, agent: str = '') -> None:
    """Compatibility helper: notifications never build or update installed software."""
    return None


def session_environment(value: dict, stage: str) -> dict | None:
    from poolhouse.board import client
    from poolhouse.workspace.notification_context import existing_board
    try:
        node = client.Client(autostart=False, timeout=2.0)
        board = existing_board(node, Path(str(value.get('cwd') or Path.cwd())))
    except (OSError, ValueError, client.NodeError) as error:
        warning(stage, error)
        return None
    if not board:
        return None
    environment = dict(os.environ)
    environment['POOLHOUSE_BOARD'] = board
    for name in ('POOLHOUSE_SESSION_ID', 'POOLHOUSE_SESSION_HARNESS', 'POOLHOUSE_WORKSPACE_AGENT', 'POOLHOUSE_SUBAGENT'):
        environment.pop(name, None)
    session = value.get('session_id')
    if session is None:
        return environment
    if not isinstance(session, str) or not session or len(session) > 256 or any(ord(char) < 33 or ord(char) > 126 for char in session):
        warning(stage, 'invalid native session_id; no session context recorded')
        return None
    environment.update(POOLHOUSE_SESSION_ID=session, POOLHOUSE_SESSION_HARNESS='claude-code')
    known = agent_name(session, str(value.get('cwd') or ''))
    if known:
        environment['POOLHOUSE_WORKSPACE_AGENT'] = known
    return environment


def agent_name(native_id: str, cwd: str = '') -> str:
    """The unique name the board gave the native session with this id in the project of ``cwd`` (default the
    working directory), or an empty string."""
    if not native_id:
        return ''
    from poolhouse.board import client
    from poolhouse.workspace.notification_context import existing_board
    try:
        node = client.Client(autostart=False, timeout=2.0)
        board = existing_board(node, Path(cwd or Path.cwd()))
        if not board:
            return ''
        try:
            return str(node.call('session_lookup', board, harness='claude-code', session=native_id)['name'])
        except client.Denied as error:
            absent = 'no session of that harness and id is registered on this board'
            if str(error) in (absent, f'denied: {absent}') and not error.grant:
                return ''
            raise
    except (ImportError, OSError, ValueError, RuntimeError, LookupError, KeyError, client.NodeError) as error:
        warning('lookup', error)
        return ''


def name_session(environment: dict, model: str, event: dict | None = None) -> str:
    """Give the session its unique name and put it in `environment`; empty (with a warning) when it has no native session."""
    session = environment.get('POOLHOUSE_SESSION_ID', '')
    if not session:
        warning('SessionStart', 'no native session id; the session cannot be given its own name')
        return ''
    from poolhouse.board import client
    from poolhouse.workspace.notification_context import existing_board
    try:
        from poolhouse.board import session as board_session
        node = client.Client(autostart=False, timeout=2.0)
        board = existing_board(node, Path(str((event or {}).get('cwd') or Path.cwd())))
        if not board:
            return ''
        name = board_session.register(node, board, board_session.Native(model, 'claude-code', session)).name
    except (ImportError, OSError, ValueError, RuntimeError, LookupError, client.NodeError) as error:
        warning('SessionStart', error)
        return ''
    environment['POOLHOUSE_WORKSPACE_AGENT'] = name
    return name


def session_env_folder(session: str) -> Path:
    """Where Claude Code keeps the shell environment files of ``session``."""
    return Path(os.environ.get('CLAUDE_CONFIG_DIR', str(Path.home() / '.claude'))) / 'session-env' / session


LOADER_LINE = re.compile(r'_poolhouse_caller=')
"""A caller line (`shell_identity.loader`), of this checkout or any other, interpreter or state folder."""


def set_session_env(path: Path, session: str, lines: list[str], stale: re.Pattern[str]) -> None:
    """Make ``path``, a shell environment file of ``session``, end with ``lines``, each once: blank lines and every line ``stale``
    finds are taken out, the others stay. The file is a private file of this user in that session's directory; anything else
    raises. It is replaced whole, so a shell reads the old text or the new one. Claude Code puts the text of these files before
    each command and, on Windows, runs none once it grows too long, so a start never adds a second copy."""
    parent = session_env_folder(session)
    if Path(session).name != session or session in ('.', '..') or path.parent != parent:
        raise ValueError('CLAUDE_ENV_FILE is not in this native session directory')
    owner = getattr(os, 'getuid', None)  # Windows has no owner or mode bits to read, and no directory descriptors
    for directory in (parent.parent.parent, parent.parent, parent):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or (owner and (info.st_uid != owner() or info.st_mode & 0o022)):
            raise ValueError('native session directory must be owned and not writable by other users')
    descriptor = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW) if owner else None
    target = path.name if owner else str(path)
    temporary = f'{target}.{os.getpid()}.tmp'
    flags = getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    try:
        if path.is_symlink():
            raise ValueError('native session exports must be a private owned regular file')
        held = ''
        try:
            file = os.open(target, os.O_RDONLY | flags, dir_fd=descriptor)
        except FileNotFoundError:
            pass
        else:
            with os.fdopen(file, encoding='utf-8', errors='surrogateescape', newline='') as source:
                info = os.fstat(source.fileno())
                if not stat.S_ISREG(info.st_mode) or (owner and (info.st_uid != owner() or info.st_mode & 0o077)):
                    raise ValueError('native session exports must be a private owned regular file')
                held = source.read()
        kept = [line for line in held.split('\n') if line.strip() and not stale.search(line)]
        text = ''.join(line + '\n' for line in (*kept, *lines))
        if text == held:
            return
        file = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | flags, 0o600, dir_fd=descriptor)
        try:
            with os.fdopen(file, 'w', encoding='utf-8', errors='surrogateescape', newline='') as output:
                output.write(text)
            os.replace(temporary, target, src_dir_fd=descriptor, dst_dir_fd=descriptor)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary, dir_fd=descriptor)
    finally:
        if descriptor is not None:
            os.close(descriptor)


def persist_line(started: dict) -> None:
    """Put into the shell environment file the harness offers, once and in place of any older one, the line that gives each shell of the session of the start event
    ``started`` the identity of its caller (`shell_identity.loader`). A start hook calls it before anything that imports the
    package, which an older Python cannot, so the line is there whatever fails next. The line counts as installed at once only
    where the harness reads the file anew (`shell_identity.READ_ANEW`); elsewhere the first shell that runs it says so."""
    target, session = os.environ.get('CLAUDE_ENV_FILE'), started.get('session_id')
    if not target or not isinstance(session, str) or not session:
        return
    try:
        import hook_state
        import shell_identity
        state = hook_state.state_dir()
        set_session_env(Path(target), session, [shell_identity.loader(state)], LOADER_LINE)
        if started.get('source') in shell_identity.READ_ANEW:
            shell_identity.mark_installed(state, session)
    except (ImportError, OSError, ValueError, AttributeError) as error:
        warning('SessionStart', error)


def persist_session(environment: dict, started: dict) -> None:
    """Put into the shell environment file the harness offers, in place of earlier ones, the exports of ``environment``, which
    name the session of the start event ``started``. Each applies only in a shell no caller line has made a subagent's, wherever in the file that line
    stands."""
    target = os.environ.get('CLAUDE_ENV_FILE')
    session = environment.get('POOLHOUSE_SESSION_ID') or started.get('session_id')
    names = [name for name in ('POOLHOUSE_SESSION_ID', 'POOLHOUSE_SESSION_HARNESS', 'POOLHOUSE_WORKSPACE_AGENT') if name in environment]
    lines = [f'[ -n "${{POOLHOUSE_SUBAGENT-}}" ] || export {name}={shlex.quote(environment[name])}' for name in names]
    if not target or not lines or not isinstance(session, str) or not session:
        return
    try:
        set_session_env(Path(target), session, lines,
                        re.compile(rf'^\[ -n "\$\{{POOLHOUSE_SUBAGENT-\}}" \] \|\| export (?:{"|".join(names)})='))
    except (OSError, ValueError, AttributeError) as error:
        warning('SessionStart', error)


def ensure_line(event: dict) -> None:
    """Give the line that names callers to a running session whose environment files hold none (one that began before the hooks
    added it), from a subagent's start event: the harness hands that hook no environment file, so the line goes to the one the
    session start hook wrote, or to a new one that sorts after it. Claude Code reads the files again after the session's own
    shell ends in another directory, and when the session starts, resumes or is cleared; the Bash hook tells the session so.
    A session with no environment directory is left alone."""
    session = event.get('session_id')
    if not isinstance(session, str) or not session or Path(session).name != session or session in ('.', '..'):
        return
    try:
        folder = session_env_folder(session)
        if not folder.is_dir():
            return
        import hook_state
        import shell_identity
        state = hook_state.state_dir()
        if shell_identity.installed(state, session):
            return
        files = sorted(folder.glob('sessionstart-hook-*.sh'), key=lambda path: (len(path.name), path.name))
        if any(shell_identity.holds_line(path.read_text(errors='replace'), state) for path in files):
            return
        target = files[-1] if files else folder / 'sessionstart-hook-9999.sh'
        set_session_env(target, session, [shell_identity.loader(state)], LOADER_LINE)
        shell_identity.owe_news(state, session)
    except (ImportError, OSError, ValueError, AttributeError) as error:
        warning('SubagentStart', error)


def bind_harness(value: dict, stage: str) -> int:
    """Records the harness process a session hook runs under (`harness_ancestry`); never blocks, so every failure is a warning."""
    try:
        from poolhouse.workspace import harness_ancestry
        harness_ancestry.on_event(value)
    except (ImportError, OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as error:
        warning(stage, error)
    return 0


def hook_notice(environment: dict, source: Path | None = None) -> str:
    """Check that git will run this checkout's hooks; post a changed problem to the board once; return the text for the agent."""
    from poolhouse import hookcheck
    repo = source or Path(__file__).resolve().parents[2]
    if not (repo / '.git').exists():
        return ''
    try:
        problems = hookcheck.inspect(repo)
        fingerprint = hookcheck.digest(problems)
        if fingerprint != hookcheck.remembered(repo):
            if problems:
                run(['poolhouse-workspace', 'announce', 'blocked', hookcheck.line(repo, problems)],
                    'SessionStart', environment=environment)
            hookcheck.remember(repo, fingerprint)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        warning('SessionStart', f'hook check: {error}')
        return ''
    return hookcheck.context(repo, problems) if problems else ''


def subagent_meta(event: dict) -> dict:
    """What the harness wrote about this subagent beside its transcript (its `description`, `agentType`, `spawnDepth`), or an empty dict."""
    session, agent = Path(str(event.get('transcript_path') or '')), str(event.get('agent_id') or '')
    if not session.name or not agent:
        return {}
    try:
        meta = json.loads((session.with_suffix('') / 'subagents' / f'agent-{agent}.meta.json').read_text())
    except (OSError, ValueError):
        return {}
    return meta if isinstance(meta, dict) else {}


def spawner_id(event: dict) -> str:
    """The agent id of the subagent that started this one, or an empty string when the main session did.

    The event itself may name it (`parent_agent_id`); otherwise the subagent's meta file in its session
    directory does (`parentAgentId`, with `spawnDepth` above 1). The transcript that holds the tool use that started it is not a
    way to find it: a fork starts with its parent's whole conversation, so a sibling's transcript holds that tool use too, and a
    subagent filed under the wrong parent is refused when it is registered again ("already registered under another parent").
    A nested subagent (`spawnDepth` above 1) whose meta file names no `parentAgentId` has no known spawner: this answers an empty
    string and the main session is its parent, a parent the board never has to refuse and a subagent never has to guess.
    """
    if event.get('parent_agent_id'):
        return str(event['parent_agent_id'])
    session, agent = Path(str(event.get('transcript_path') or '')), str(event.get('agent_id') or '')
    if not session.name or not agent:
        return ''
    try:
        meta = json.loads((session.with_suffix('') / 'subagents' / f'agent-{agent}.meta.json').read_text())
        return str(meta.get('parentAgentId') or '') if int(meta.get('spawnDepth') or 1) > 1 else ''
    except (OSError, ValueError, TypeError):
        return ''


def parent_environment(event: dict, stage: str) -> dict | None:
    """The environment of the identity that started this subagent: the subagent that spawned it, else the main session."""
    environment = session_environment(event, stage)
    if environment is None:
        return None
    above = agent_name(spawner_id(event), str(event.get('cwd') or ''))
    if above:
        environment['POOLHOUSE_WORKSPACE_AGENT'] = above
    return environment


def own_environment(event: dict, stage: str) -> dict | None:
    """The environment of a subagent acting as itself, or None when the board has not named it."""
    import subagent_records
    environment = session_environment(event, stage)
    name = agent_name(subagent_records.native_key(str(event.get('agent_id') or '')) if event.get('agent_id') else '',
                      str(event.get('cwd') or ''))
    if environment is None or not name:
        return None
    environment['POOLHOUSE_WORKSPACE_AGENT'] = name
    return environment
