"""The owner's word: whether the person at this session asked for the one thing a guard is about to refuse.

Claude Code writes a transcript of the session and says there who wrote each row. A person's message is marked as one; a message of
another session, a subagent's report, a scheduled prompt, a tool result and a web page are not. A guard reads it when a call is one
grantable action and nothing else, and lets it run when a message of the last hour asks for it by name, or says yes to a question
that named it. What is read here is matched strictly: a request missed costs one question, a request imagined costs the owner's work.
Standard library only: the guards load it by file. docs/owner-word.md."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import time
from datetime import datetime
from pathlib import Path

__all__ = ["asks", "decide", "is_transcript", "question", "word_for"]

LASTS_S = 3600
"""How long an owner's request stands."""
TAIL_BYTES = 8 << 20
PASTED_LINES = 12
"""A message with more lines than this is taken to hold pasted material: it grants nothing by itself."""
REUSABLE = frozenset({"change-guard"})
"""Actions one request covers until it expires; every other is spent by the call it allows."""
REVIEWED = frozenset({"push-tag", "publish-release"})
"""Actions that publish, which also need the review a push of main needs."""
PROTECTED = ("main", "master")
FAULTS = (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RuntimeError, subprocess.SubprocessError)
"""What reading a transcript and a command can raise, a nesting too deep included (RuntimeError)."""
CLAIM = "import json, sys; from poolhouse import owneraudit; sys.stdout.write(owneraudit.claim(json.load(sys.stdin)))"

_WORD = r"""(?:'[^'\n]*'|"[^"\n$`]*"|[^\s;&|<>()$`'"]+)"""
CD = re.compile(rf"[ \t]*cd[ \t]+(?P<to>{_WORD})[ \t]*&&[ \t]*")
REDIRECTS = re.compile(rf"(?:[ \t]+(?:[0-9]?>&[0-9]|(?:&|[0-9])?>>?[ \t]*{_WORD}))*[ \t]*\n?\Z")
QUOTED = re.compile(r"""'[^']*'|"(?:\\.|[^"\\$`])*\"""")
GUARD_FILE = re.compile(r"/\.git/(hooks(?:/[^/]+)*|config|config\.worktree|worktrees/[^/]+/config\.worktree)$")
TRANSCRIPT = re.compile(r"/\.claude[\w-]*/projects/[^/]+/.*\.(?:jsonl|meta\.json)$")
PUSH_OPTIONS = frozenset({"--delete", "-d", "--force", "-f", "--force-with-lease", "--no-verify"})

LEAD = (r"(?:^|[,;]|\b(?:and|then|also|yes|ok|okay|please|so|now|just|sure|you can|you should|you may|you must|i want you to|"
        r"i need you to|let's|lets|go ahead and|can you|could you|would you|will you)\b)"
        r"(?:\W*\b(?:please|just|now|also|then|go ahead and|and)\b)*[\s\"'`*]*")
"""Where a clause starts, so that a verb after it tells the reader to do something."""
NEGATED = re.compile(r"\b(?:don'?t|do not|never|not|no need|without|stop|avoid|instead of|rather than|can'?t|cannot|shouldn'?t|"
                     r"won'?t|if|unless|when|why)\b", re.I)
POLITE = re.compile(r"\W*(?:(?:yes|ok|okay|so|and)\W+)?(?:please\b|(?:can|could|would|will) you\b)", re.I)
YES = re.compile(r"\W*(?:yes|y|yeah|yep|yup|ok|okay|sure|go ahead|do it|please do|approved?|confirmed?)\b", re.I)
HEDGED = re.compile(r"\b(?:but|not|don'?t|except|only|wait|no|instead|unless|if|after|before|later|first)\b|\?\s*\Z", re.I)
STOP = re.compile(r"\W*(?:no|nope|stop|don'?t|do not|wait|cancel|hold)\b", re.I)


def _repository(here: Path) -> str:
    """The git folder the checkouts of the repository at ``here`` share, links resolved; empty when there is none."""
    try:
        done = subprocess.run(["git", "-C", str(here), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                              capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return os.path.realpath(done.stdout.strip()) if done.stdout.strip() else ""


def _guard_file(word: str, here: Path, rules) -> str:
    """The name, from the repository's root, of the hook or git config file ``word`` names; empty for anything else, another
    repository's included."""
    named = Path(os.path.normpath(here / rules.expand(word))).as_posix()
    found = GUARD_FILE.search(named)
    common = found and _repository(here)
    if not common or os.path.realpath(named[:found.start()] + "/.git") != common:
        return ""
    return f".git/{found[1]}"


def _one_command(command: str, cwd: str, rules) -> tuple[list[str], Path] | None:
    """The words of a line that is one command, but for a leading `cd PATH &&` and output redirects, and the folder it runs in."""
    here = Path(cwd or ".")
    if lead := CD.match(command):
        here, command = here / rules.expand(lead["to"]), command[lead.end():]
    command = REDIRECTS.sub("", command)
    if re.search(r"[;&|<>()`$\n]", QUOTED.sub("", command)):
        return None
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    return (words, here) if words else None


def _push(flags: list[str], refs: list[str]) -> list[tuple[str, str]]:
    """What a `git push` of ``refs`` with ``flags`` asks for, when every ref is one grantable action."""
    if any(f not in PUSH_OPTIONS and not f.startswith("--force-with-lease=") for f in flags):
        return []
    deletes = "--delete" in flags or "-d" in flags
    forces = any(f == "-f" or f.startswith("--force") for f in flags)
    out = [("skip-hooks", "push")] if "--no-verify" in flags else []
    for ref in refs:
        name = ref.lstrip("+:").rsplit(":", 1)[-1].removeprefix("refs/heads/")
        if ref.startswith("refs/tags/"):
            out.append(("push-tag", ref.removeprefix("refs/tags/")))
        elif not name or name in PROTECTED or name.startswith("refs/"):
            return []
        elif deletes or ref.startswith(":"):
            out.append(("delete-branch", name))
        elif (forces or ref.startswith("+")) and name != "HEAD":
            out.append(("force-push", name))
        else:
            return []
    return out


def _git(words: list[str]) -> list[tuple[str, str]]:
    rest = words[1:]
    if not rest or rest[0].startswith("-"):   # `-C`, `-c` and the like change which repository or what git runs
        return []
    sub, args = rest[0], rest[1:]
    flags = [a for a in args if a.startswith("-")]
    if sub == "push":
        plain = [a for a in args if not a.startswith("-")]
        return _push(flags, plain[1:]) if plain[:1] == ["origin"] else []
    if sub == "add":
        return [("stage-all", "")] if any(a in ("-A", "--all", ".", "-u", "--update") for a in args) else []
    if sub == "commit":
        out = [("stage-all", "")] if any(f == "--all" or re.fullmatch(r"-[a-zA-Z]*a[a-zA-Z]*", f) for f in flags) else []
        skips = "--no-verify" in flags or any(re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*", f) for f in flags)
        return out + ([("skip-hooks", "commit")] if skips else [])
    return [("stash", "")] if sub == "stash" and args[:1] not in (["list"], ["show"]) else []


def _gh(words: list[str], here: Path, rules) -> list[tuple[str, str]]:
    rest = words[1:]
    if rest[:1] == ["release"] and len(rest) > 2 and rest[1] in ("create", "edit", "upload", "delete"):
        elsewhere = any(a.startswith(("-R", "--repo")) for a in rest)
        verb = "delete-release" if rest[1] == "delete" else "publish-release"
        return [] if elsewhere or rest[2].startswith("-") else [(verb, rest[2])]
    if rest[:1] == ["api"] and len(rest) == 4:
        method = next((rest[i + 1] for i, a in enumerate(rest[:-1]) if a in ("-X", "--method")), "")
        endpoint = next((a for i, a in enumerate(rest[1:], 1) if a not in ("-X", "--method", method)), "")
        found = re.fullmatch(r"/?repos/([^/]+/[^/]+)/git/refs/heads/(.+)", endpoint)
        if method.upper() == "DELETE" and found and found[2] not in PROTECTED and \
                (found[1] == "{owner}/{repo}" or rules.here_is(str(here), found[1])):
            return [("delete-branch", found[2])]
    return []


def _files(words: list[str], here: Path, rules) -> list[tuple[str, str]]:
    """The hook and git config files an `rm`, `cp`, `mv` or `chmod` writes, when it writes nothing else."""
    verb, names = words[0], [w for w in words[1:] if not w.startswith("-")]
    if verb in ("cp", "mv"):
        if len(names) != 2:
            return []
        source, dest = names
        if (here / dest).is_dir():
            dest = f"{dest}/{Path(source).name}"
        names = [dest, source] if verb == "mv" and _guard_file(source, here, rules) else [dest]
    elif verb == "chmod":
        names = names[1:]
    elif verb != "rm":
        return []
    found = [_guard_file(name, here, rules) for name in names]
    return [("change-guard", target) for target in found] if found and all(found) else []


def asks(tool: str, given: dict, cwd: str, rules) -> list[tuple[str, str]]:
    """The ``(action, target)`` pairs the tool call is, when it is grantable actions and nothing else; an empty list otherwise.
    ``rules`` is `worktreerules`."""
    if tool not in ("Bash", "Monitor"):
        path = str(given.get("file_path") or given.get("notebook_path") or "")
        target = _guard_file(path, Path(cwd or "."), rules) if path else ""
        return [("change-guard", target)] if target else []
    read = _one_command(str(given.get("command") or ""), cwd, rules)
    if read is None:
        return []
    words, here = read
    if here != Path(cwd or ".") and _repository(here) != _repository(Path(cwd or ".")):
        return []
    secret = rules.protected().secret
    if any(secret(os.path.normpath(here / rules.expand(part))) for word in words for part in word.split("=")):
        return []
    if words[0] == "git":
        return _git(words)
    return _gh(words, here, rules) if words[0] == "gh" else _files(words, here, rules)


def _named(target: str) -> str:
    return rf"(?<![\w.-])(?:refs/(?:heads|tags)/|origin/)?{re.escape(target)}(?![\w-]|[./]\w)"


def _ways(action: str, target: str) -> list[tuple[str, str]]:
    """``(verbs, object)`` pairs, either of which asks for ``action`` on ``target``."""
    if action == "delete-branch":
        return [("delete|remove|drop|prune|kill|clean up|get rid of", _named(target))]
    if action == "force-push":
        return [("force.?push|overwrite", _named(target))]
    if action == "push-tag":
        return [("push|publish|tag|release|cut|ship", _named(target))]
    if action == "publish-release":
        return [("release|publish|upload|create|cut|ship|edit|update", _named(target))]
    if action == "delete-release":
        return [("delete|remove|unpublish", _named(target))]
    if action == "stage-all":
        return [("stage|add|commit", r"\beverything\b|\ball (?:the |of the |my )?(?:files|changes)\b"),
                ("run|use", r"git add -A|git commit -a")]
    if action == "stash":
        return [("stash", "stash"), ("run|use", "git stash")]
    if action == "skip-hooks":
        return [("skip|bypass", r"\b(?:hooks?|checks?)\b"), ("commit|push|use|run", r"--no-verify|\bno[- ]verify\b")]
    name = target.rsplit("/", 1)[-1]
    verbs = "replace|remove|delete|edit|update|change|overwrite|rewrite|fix|install|move|write|add"
    if name.startswith("config"):
        return [(verbs, r"\.git/config|\bgit config\b")]
    words = [re.escape(target), r"\.git/hooks", r"\bgit hooks?\b",
             r"\b(?:the|those|these|installed|obsolete|old|stale) (?:[\w-]+ ){0,3}?hooks?\b"]
    if name != "hooks":
        words.append(rf"(?<![\w-]){re.escape(name)}(?![\w-])")
    return [(verbs, "|".join(words))]


def question(action: str, target: str) -> str:
    """The question whose yes asks for ``action`` on ``target``."""
    return {"delete-branch": f"Delete the remote branch {target}?", "force-push": f"Force-push the branch {target}?",
            "push-tag": f"Push the tag {target}?", "publish-release": f"Publish the release {target}?",
            "delete-release": f"Delete the release {target}?", "change-guard": f"Change {target}?",
            "stage-all": "Stage everything with git add -A?", "stash": "Run git stash?",
            "skip-hooks": f"Skip the git hooks for this {target}?"}[action]


def _sentences(text: str) -> list[str]:
    """The sentences a person wrote themselves: not a tagged block (pasted content, an editor's selection, a command's output), a
    fenced block, a quoted line or a long quoted passage."""
    text = re.sub(r"<([a-z][\w-]*)\b[^>]*>(?:.*?</\1>|.*\Z)", " ", text, flags=re.S)
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(">"))
    text = re.sub(r'"[^"\n]{20,}"', " ", text)
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def _requests(text: str, action: str, target: str) -> bool:
    """Whether a person's message tells the reader to do ``action`` on ``target``."""
    if len([line for line in text.splitlines() if line.strip()]) > PASTED_LINES:
        return False
    for sentence in _sentences(text):
        if sentence.endswith("?") and not POLITE.match(sentence):
            continue
        for verbs, thing in _ways(action, target):
            for told in re.finditer(rf"{LEAD}(?P<verb>{verbs})\b", sentence, re.I):
                named = re.compile(thing, re.I if action not in ("delete-branch", "force-push") else 0)
                found = named.search(sentence, told.start("verb"))
                if found and not NEGATED.search(sentence[:found.end()]):
                    return True
    return False


def _names(text: str, action: str, target: str) -> bool:
    """Whether a question, or the label of an answer, names both ``action`` and ``target``."""
    flags = re.I if action not in ("delete-branch", "force-push") else 0
    return not NEGATED.search(text) and any(re.search(rf"\b(?:{verbs})\b", text, re.I) and re.search(thing, text, flags)
                                            for verbs, thing in _ways(action, target))


def _text(content) -> str:
    if isinstance(content, str):
        return content
    blocks = content if isinstance(content, list) else []
    return "\n".join(str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")


def _blocks(row: dict, kind: str) -> list[dict]:
    message = row.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return [b for b in content if isinstance(b, dict) and b.get("type") == kind] if isinstance(content, list) else []


def _human(held) -> bool:
    return isinstance(held, dict) and isinstance(held.get("origin"), dict) and held["origin"].get("kind") == "human"


def _person(row: dict) -> str:
    """The text of a row a person wrote; empty for every other row."""
    if row.get("type") == "user" and _human(row) and not row.get("isMeta"):
        typed = row.get("promptSource") in ("typed", "queued") and row.get("turnOrigin") == "human"
        return _text((row.get("message") or {}).get("content")) if typed else ""
    held = row.get("attachment") if row.get("type") == "attachment" else None
    if _human(held) and held.get("type") == "queued_command":
        return _text(held.get("prompt"))
    return ""


def _answers(row: dict, dialogs: set[str]) -> list[tuple[str, str]]:
    """The questions and answers of a question dialog a person answered; only its own tool's result counts."""
    result = row.get("toolUseResult")
    if row.get("type") != "user" or not isinstance(result, dict) or not isinstance(result.get("answers"), dict):
        return []
    if not any(b.get("tool_use_id") in dialogs for b in _blocks(row, "tool_result")):
        return []
    return [(str(q), a) for q, a in result["answers"].items() if isinstance(a, str)]


def _at(row: dict) -> float:
    try:
        return datetime.fromisoformat(str(row.get("timestamp")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def word_for(rows: list[dict], action: str, target: str, now: float) -> dict | None:
    """The row in which the person asked for ``action`` on ``target`` and has not taken it back: ``{"said", "words"}``."""
    found: tuple[str, str, float] | None = None
    asked, dialogs = "", set()
    for row in rows:
        if row.get("isSidechain"):
            continue
        if row.get("type") == "assistant":
            dialogs.update(b.get("id") for b in _blocks(row, "tool_use") if b.get("name") == "AskUserQuestion")
            asked = "\n".join(str(b.get("text") or "") for b in _blocks(row, "text")) or asked
            continue
        said = []
        if text := _person(row):
            yes = YES.match(text) and not HEDGED.search(text) \
                and any(s.endswith("?") and _names(s, action, target) for s in _sentences(asked))
            said, asked = [(text, bool(yes) or _requests(text, action, target))], ""
        for wording, answer in _answers(row, dialogs):
            agreed = YES.match(answer) and not HEDGED.search(answer) and _names(wording, action, target)
            said.append((answer, bool(agreed) or bool(not STOP.match(answer) and _names(answer, action, target))))
        for text, grants in said:
            if STOP.match(text):
                found = None
            elif grants:
                found = (str(row.get("uuid") or ""), text[:300], _at(row))
    return {"said": found[0], "words": found[1]} if found and now - found[2] <= LASTS_S else None


def _rows(path: Path) -> list[dict]:
    try:
        with path.open("rb") as handle:
            handle.seek(max(0, path.stat().st_size - TAIL_BYTES))
            lines = handle.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def _briefed(transcript: Path, agent: str, action: str, target: str) -> bool:
    """Whether the lead's brief to this subagent hands it the owner's word for this: a line `owner-grant: ACTION TARGET`. A
    helper of a helper has none, since its brief is not the lead's."""
    if not re.fullmatch(r"[\w-]+", agent):
        return False
    folder = transcript.with_suffix("") / "subagents"
    try:
        depth = json.loads((folder / f"agent-{agent}.meta.json").read_text("utf-8")).get("spawnDepth")
        with (folder / f"agent-{agent}.jsonl").open("rb") as handle:
            brief = json.loads(handle.readline(1 << 20))
    except (OSError, ValueError, AttributeError):
        return False
    named = r"\s+" + re.escape(target) if target else ""
    line = rf"(?m)^\s*owner-grant:\s*{action}{named}\s*$"
    return depth == 1 and bool(re.search(line, _text((brief.get("message") or {}).get("content"))))


def is_transcript(path: str, event: dict, rules) -> bool:
    """Whether a write to ``path``, as named or with links resolved, writes a session transcript, which only the harness does."""
    if not path:
        return False
    named = os.path.normpath(Path(str(event.get("cwd") or ".")) / rules.expand(path))
    session = str(event.get("transcript_path") or "")
    folder = os.path.realpath(Path(session).parent) + os.sep if session else None
    for place in (named, os.path.realpath(named)):
        if place.endswith((".jsonl", ".meta.json")) and (
                (folder and os.path.realpath(place).startswith(folder)) or TRANSCRIPT.search(place.replace(os.sep, "/"))):
            return True
    return False


def decide(event: dict, rules, refusal: str) -> str:
    """``refusal`` of the call ``event``, after the owner's word: empty when every action the call is was asked for, and the refusal
    with what would get it when not. A call that is not grantable actions alone keeps its refusal as it is, and so does one this
    cannot judge. ``rules`` is `worktreerules`."""
    try:
        return _decide(event, rules, refusal)
    except FAULTS as error:   # a fault here must leave the refusal standing, never let the call through
        return refusal and f"{refusal}\nThe owner's word could not be read ({type(error).__name__}: {error})."


def _decide(event: dict, rules, refusal: str) -> str:
    cwd = str(event.get("cwd") or "")
    given = event.get("tool_input")
    found = asks(str(event.get("tool_name") or ""), given if isinstance(given, dict) else {}, cwd, rules)
    if not found:
        return refusal
    transcript, agent = Path(str(event.get("transcript_path") or "")), str(event.get("agent_id") or "")
    rows = _rows(transcript) if event.get("transcript_path") else []
    uses = []
    for action, target in found:
        word = word_for(rows, action, target, time.time())
        if word is None or (agent and not _briefed(transcript, agent, action, target)):
            if not refusal:
                return ""
            how = (f"a helper uses the owner's word only when the lead's brief to it holds `owner-grant: {action} {target}`; "
                   "otherwise report this to your lead." if agent else
                   f"ask them \"{question(action, target)}\" and run this same command, alone, after their yes.")
            return f"{refusal}\nIf the owner asked for this: {how}"
        uses.append({"action": action, "target": target, "reusable": action in REUSABLE, **word})
    if any(action in REVIEWED for action, _ in found) and (why := rules.release_refusal(cwd)):
        return f"blocked: the owner asked for this; publishing also needs the review a push of main needs: {why}"
    failed = [b.get("tool_use_id") for row in rows for b in _blocks(row, "tool_result") if b.get("is_error")]
    request = {"session": str(event.get("session_id") or ""), "call": str(event.get("tool_use_id") or ""), "agent": agent,
               "uses": uses, "failed": failed}
    try:
        done = rules.in_package(CLAIM, [], cwd, json.dumps(request))
        why = done.stdout.strip() if not done.returncode else (done.stderr.strip().splitlines() or ["it ended with no error"])[-1]
    except (OSError, subprocess.SubprocessError) as error:
        why = str(error)
    if why:
        return f"{refusal}\nThe owner's word was not used: {why}." if refusal else ""
    return ""
