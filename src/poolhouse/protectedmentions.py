"""Telling a command that only names a protected path from one that reads or writes it, for `protectedwrites`.

What cannot be told is judged as reaching the path. Standard library only: `protectedwrites` loads this file by file.
"""

from __future__ import annotations

import ast
import importlib.util
import re
import shlex
from collections.abc import Mapping
from pathlib import Path

_spec = importlib.util.spec_from_file_location("_poolhouse_protectedstate", Path(__file__).with_name("protectedstate.py"))
state = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(state)

SECRET = "(?:" + "|".join(map(re.escape, state.SECRETS)) + r")(?![\w-])"
"""A secret of the state folder (`protectedstate.SECRETS`) as a pattern, from the folder down."""
KEPT = re.compile(r"\.poolhouse/(" + SECRET + r"|authority|schedule/)", re.I)
MENTION = re.compile(r"\.git/hooks|" + KEPT.pattern, re.I)
"""What code run from a shell may not reach: git's hooks, the state folder's keys, tokens and sign-in secrets, the authority registry and
stored jobs. Code that only names git's settings or a guard's file runs (a test or a document does); writing those by redirect, copy,
edit in place or `git config` is refused."""
PLACED = re.compile(r"(^|/)\.poolhouse/" + SECRET + r"(/|$)", re.I)
HOLDERS = tuple(sorted({name.rsplit("/", 1)[0] for name in state.SECRETS if "/" in name}))
"""The folders under the state folder that hold a secret: reading one of them whole reads it."""
SCRIPT_BYTES = 65536
PROSE_VERBS = frozenset({"gh", "git", "poolhouse-workspace", "lead-review"})
PROSE_FLAGS = frozenset({"--body", "--title", "--note", "--notes", "--subject", "--message"})
"""Options of those programs whose value is text they post or record, never a file they open."""
PLAIN_FLAG = re.compile(r"-[ivnrRlwxcHhoqsEFPIa]+|--[a-z-]+=.*|--")
"""A search option that takes no word of its own, so the word after the options is the pattern."""
SHELL_CODE = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
"""The shells whose code the rules read as commands. Another shell's (fish), and a file `source` runs in this shell, are judged by
their text."""
PYTHON_CODE = ("python", "python3")
"""The interpreters whose inline code is judged as Python; the code of any other word is a word like the rest."""
HANDS_ON = re.compile(r"\$\(|`|\b(for|select|read|mapfile|readarray|xargs)\b")
"""How shell code gives a name it holds to another command: a substitution, a loop, `read` or `xargs`."""
QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\$`])*\"")
"""A quoted word that runs nothing."""
REACHES_OUT = frozenset({"__builtins__", "__import__", "eval", "exec", "globals", "redirect_stdout", "setattr", "stdout", "vars"})
"""Names through which Python code can make `print` or a docstring mean something else, or send what is printed elsewhere."""


def in_secret(path: str, roots: list[str]) -> bool:
    """Whether ``path`` lies in a secret of the account's state folder or of one of ``roots``, case-folded state folders."""
    low = path.casefold()
    places = (f"{root}/{name}" for root in roots for name in state.SECRETS)
    return bool(PLACED.search(path)) or any(low == place or low.startswith(place + "/") for place in places)


def flatten(command: str) -> str:
    """A shell command without its comments and with each newline outside quotes turned into a `;`. A `#` starts a comment only
    outside quotes at the start of a word; a backslash keeps the quote after it from opening or closing one."""
    out: list[str] = []
    quote, previous, escaped, comment, ansi = "", " ", False, False, False
    for char in command:
        if comment and char != "\n":
            continue
        comment = False
        if escaped:
            escaped = False
        elif char == "\\" and (quote != "'" or ansi):
            escaped = True
        elif quote:
            if char == quote:
                quote, ansi = "", False
        elif char in "'\"":
            quote, ansi = char, char == "'" and previous == "$"
        elif char == "\n":
            char = ";"
        elif char == "#" and previous in " \t\n;&|()":
            comment = True
            continue
        out.append(char)
        previous = char
    return "".join(out)


def clear(flat: str) -> bool:
    """Whether a flattened command line splits into words the way a shell would split it: its quotes close and it has none of the
    `$'...'` form, which is read here as something else."""
    try:
        shlex.split(flat)
    except ValueError:
        return False
    return "$'" not in flat


def diverts(line: str, words: list[str]) -> bool:
    """Whether what the commands of the flattened ``line``, split into ``words``, print may be used again: through a pipe or a
    file, out of a function, `coproc` or zsh's `=( )`, or by `$_`, which holds a command's last word."""
    for i, word in enumerate(words):
        if not word or set(word) - set("();<>|&"):
            continue
        after = words[i + 1:i + 2]
        copies = word.endswith(">&") and re.fullmatch(r"\d+|-", "".join(after))  # `2>&1` writes no file
        if "|" in word.replace("||", "") or (">" in word and not copies) or "()" in word or (word == "(" and after == [")"]):
            return True
    return bool({"function", "coproc"} & set(words) or re.search(r"=\(|\$\{?_\b", line))


def operands(rest: list[str], printed: bool, shells: frozenset[str] | None) -> list[str]:
    """The words of the command ``rest`` that may name a path it opens. A word that names a protected path is left out where the
    command only prints it (``printed``: what it prints goes to no file, pipe or other command), searches for it or posts it as
    text, or where it is code judged by itself: Python's, and that of one of ``shells``. None for ``shells``: the line could not
    be split with certainty, and nothing is left out for being a mention."""
    verb = rest[0].rsplit("/", 1)[-1]
    routed = verb == "poolhouse" and rest[1:2] == ["workspace"]
    said = rest[1:] if routed else rest  # the workspace command and its words, however it was reached
    quiet: set[int] = set()
    if shells is not None:
        if verb in ("echo", "printf") and printed and "-v" not in rest:
            quiet.update(range(1, len(rest)))
        elif verb in ("grep", "egrep", "fgrep", "rg"):
            quiet.update(_pattern_at(rest))
        elif verb in PROSE_VERBS or routed:
            posts = (routed or verb == "poolhouse-workspace") and (said[1:2] in (["announce"], ["send"]) or said[1:3] == ["board", "post"])
            quiet.update(i for i, word in enumerate(rest) if i and (
                rest[i - 1] in PROSE_FLAGS or word.partition("=")[0] in PROSE_FLAGS or (posts and any(c.isspace() for c in word))))
        inline = r"-c" if verb in PYTHON_CODE else r"-[a-z]*c" if verb in shells else ""
        quiet.update(next(([i + 1] for i in range(1, len(rest) - 1) if inline and re.fullmatch(inline, rest[i])), []))
    return [word for i, word in enumerate(rest)
            if not (i in quiet and KEPT.search(word)) and not (i and rest[i - 1] in ("-m", "--message"))]


def _pattern_at(rest: list[str]) -> list[int]:
    """Where a search command names what it searches for, when that can be told."""
    if "--files" in rest:
        return []
    options = rest[:rest.index("--")] if "--" in rest else rest  # after `--` no word is an option
    given = [i + 1 for i, word in enumerate(options[:-1]) if word in ("-e", "--regexp")]
    if given or any(_gives_a_pattern(word) for word in options[1:]):
        return given
    for i, word in enumerate(rest[1:], 1):
        if not word.startswith("-"):
            return [i]
        if not PLAIN_FLAG.fullmatch(word):
            break
    return []


def _gives_a_pattern(option: str) -> bool:
    """Whether a search option names the pattern or a file of patterns, spelled out or cut short as GNU grep allows."""
    long = option[2:].split("=", 1)[0] if option.startswith("--") else ""
    return bool(re.match(r"-[a-zA-Z0-9]*[ef]", option) or (long and ("regexp".startswith(long) or "file".startswith(long))))


def script_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:SCRIPT_BYTES] if path.is_file() else ""
    except OSError:
        return ""


def reached(reader, rest: list[str], bodies: list[str], interpreters: Mapping[str, str], depth: int) -> tuple[str, str]:
    """Why code the command ``rest`` hands an interpreter, or runs as a script file, may not run: the reason shell code is refused
    for when ``reader`` (a `protectedwrites.Reader`) reads it as commands, and the protected path other code reaches.
    ``interpreters`` gives the flag of each one's inline code (a shell of `SHELL_CODE` also takes it bundled, as `-lc`). Only code
    that names a protected path is judged: shell code as commands, Python by what it may open, any other language by its text."""
    shell, verb, args = reader.shell, rest[0].rsplit("/", 1)[-1], rest[1:]
    flag = interpreters.get(verb)
    if flag is not None:
        asked = re.compile(r"-[a-z]*c").fullmatch if verb in SHELL_CODE else (lambda word: word == flag)
        texts = [*next(([args[i + 1]] for i in range(len(args) - 1) if asked(args[i])), []), *bodies]
        scripts = [a for a in args if not a.startswith("-")]
        if scripts and not shell.guarded(scripts[:1]):
            texts.append(script_text(shell.here / scripts[0]))
        language = "shell" if verb in SHELL_CODE else "python" if verb.startswith("python") else "other"
    elif "/" in rest[0] and not shell.guarded(rest[:1]):
        texts = [script_text(shell.here / rest[0])]
        first = texts[0].split("\n", 1)[0]
        language = ("shell" if re.match(r"#!.*[/ ](ba|z|da|k)?sh\b", first)
                    else "python" if re.match(r"#!.*python", first) else "other")
    else:
        return "", ""
    mention = MENTION if shell.repository() else KEPT
    for text in texts:
        if found := mention.search(text):
            if language == "shell":
                if why := reader.inside(text, depth):
                    return why, ""
                if _hands_on(text, mention):
                    return "", found.group(0)
            elif named := (python_reaches(text, mention, not reader.sent) if language == "python" else found.group(0)):
                return "", named
    return "", ""


def _hands_on(code: str, mention: re.Pattern[str]) -> bool:
    """Whether shell code that names a protected path may give the name to a command as data the rules do not follow: it holds a
    here-string or an inner heredoc, or, where the name stands outside a comment, one of `HANDS_ON`."""
    flat = flatten(code)
    return "<<" in flat or bool(mention.search(flat) and HANDS_ON.search(QUOTED.sub("''", flat)))


def python_reaches(code: str, mention: re.Pattern[str], printed: bool) -> str:
    """The first protected path Python ``code`` may open: one its text names where the name can go on to be used. A comment, a
    docstring and a side of a comparison only mention it, and so does an argument of `print` where what is printed goes nowhere
    else (``printed``). Code that does not parse is judged by its text."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        found = mention.search(code)
        return found.group(0) if found else ""
    nodes = list(ast.walk(tree))
    harmless = _only_mentioned(nodes, printed)
    for node in nodes:
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)) and id(node) not in harmless:
            text = node.value if isinstance(node.value, str) else node.value.decode("utf-8", "replace")
            if found := mention.search(text):
                return found.group(0)
    return ""


def _only_mentioned(nodes: list[ast.AST], printed: bool) -> set[int]:
    """The ids of the constants whose value goes nowhere."""
    names = {n.id for n in nodes if isinstance(n, ast.Name)} | {n.attr for n in nodes if isinstance(n, ast.Attribute)}
    names |= {n.name for n in nodes if isinstance(n, ast.alias)}
    printing = printed and not names & REACHES_OUT and not any(_rebinds_print(n) for n in nodes)
    out: set[int] = set()
    for node in nodes:
        values: list[ast.expr] = []
        if isinstance(node, ast.Expr) and "__doc__" not in names:
            values = [node.value]
        elif isinstance(node, ast.Compare):
            values = [node.left, *node.comparators]
        elif printing and isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print" and not any(
                keyword.arg in (None, "file") for keyword in node.keywords):
            values = [part for arg in node.args for part in (arg.values if isinstance(arg, ast.JoinedStr) else [arg])]
        out.update(id(value) for value in values if isinstance(value, ast.Constant))
    return out


def _rebinds_print(node: ast.AST) -> bool:
    if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, (ast.Store, ast.Del)):
        return "print" in (getattr(node, "id", ""), getattr(node, "attr", ""))
    if isinstance(node, ast.alias):
        return node.name == "*" or (node.asname or node.name) == "print"
    if isinstance(node, ast.arg):
        return node.arg == "print"
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == "print"
