"""Telling a command that only names a protected path from one that reads or writes it, for `protectedwrites`.

What cannot be told is judged as reaching the path. Standard library only: `protectedwrites` loads this file by file.
"""

from __future__ import annotations

import ast
import re
import shlex
from collections.abc import Callable, Mapping
from pathlib import Path

KEPT = re.compile(r"\.poolhouse/(person|node/client|node/person|authority)", re.I)
MENTION = re.compile(r"\.git/hooks|" + KEPT.pattern, re.I)
"""What code run from a shell may not reach: git's hooks, the owner's keys, the session tokens and the authority registry. Code that only
names git's settings or a guard's file runs (a test or a document does); writing those by redirect, copy, edit in place or `git config`
is refused."""
SCRIPT_BYTES = 65536
PROSE_VERBS = frozenset({"gh", "git", "poolhouse-workspace", "lead-review"})
PROSE_FLAGS = frozenset({"--body", "--title", "--note", "--notes", "--subject", "--message"})
"""Options of those programs whose value is text they post or record, never a file they open."""
PLAIN_FLAG = re.compile(r"-[ivnrRlwxcHhoqsEFPIa]+|--[a-z-]+=.*|--")
"""A search option that takes no word of its own, so the word after the options is the pattern."""
REACHES_OUT = frozenset({"__builtins__", "__import__", "eval", "exec", "globals", "setattr", "vars"})
"""Names through which Python code can make `print` or a docstring mean something else."""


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


def operands(rest: list[str], printed: bool, shells: frozenset[str] | None) -> list[str]:
    """The words of the command ``rest`` that may name a path it opens. A word that names a protected path is left out where the
    command only prints it (``printed``: what it prints goes to no file, pipe or other command), searches for it or posts it as
    text, or where it is code judged by itself: Python's, and that of one of ``shells``. None for ``shells``: the line could not
    be split with certainty, and nothing is left out for being a mention."""
    verb = rest[0].rsplit("/", 1)[-1]
    quiet: set[int] = set()
    if shells is not None:
        if verb in ("echo", "printf") and printed and "-v" not in rest:
            quiet.update(range(1, len(rest)))
        elif verb in ("grep", "egrep", "fgrep", "rg"):
            quiet.update(_pattern_at(rest))
        elif verb in PROSE_VERBS:
            posts = verb == "poolhouse-workspace" and (rest[1:2] in (["announce"], ["send"]) or rest[1:3] == ["board", "post"])
            quiet.update(i for i, word in enumerate(rest) if i and (
                rest[i - 1] in PROSE_FLAGS or word.partition("=")[0] in PROSE_FLAGS or (posts and any(c.isspace() for c in word))))
        inline = r"-c" if verb.startswith("python") else r"-[a-z]*c" if verb in shells else ""
        quiet.update(next(([i + 1] for i in range(1, len(rest) - 1) if inline and re.fullmatch(inline, rest[i])), []))
    return [word for i, word in enumerate(rest)
            if not (i in quiet and KEPT.search(word)) and not (i and rest[i - 1] in ("-m", "--message"))]


def _pattern_at(rest: list[str]) -> list[int]:
    """Where a search command names what it searches for, when that can be told."""
    if "--files" in rest:
        return []
    given = [i + 1 for i, word in enumerate(rest[:-1]) if word in ("-e", "--regexp")]
    if given or any(re.match(r"-[a-zA-Z]*[ef]|--(regexp|file)\b", word) for word in rest[1:]):
        return given
    for i, word in enumerate(rest[1:], 1):
        if not word.startswith("-"):
            return [i]
        if not PLAIN_FLAG.fullmatch(word):
            break
    return []


def script_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:SCRIPT_BYTES] if path.is_file() else ""
    except OSError:
        return ""


def reached(rest: list[str], bodies: list[str], shell, interpreters: Mapping[str, str], run: Callable[[str], str]) -> tuple[str, str]:
    """Why code the command ``rest`` hands an interpreter, or runs as a script file, may not run: the reason shell code is refused
    for when it is read as commands (``run``), and the protected path other code reaches. ``interpreters`` gives the flag of each
    one's inline code, empty for a shell. Only code that names a protected path is judged: Python by what it may open, any other
    language by its text."""
    verb, args = rest[0].rsplit("/", 1)[-1], rest[1:]
    flag = interpreters.get(verb)
    if flag is not None:
        asked = (lambda word: word == flag) if flag else re.compile(r"-[a-z]*c").fullmatch
        texts = [*next(([args[i + 1]] for i in range(len(args) - 1) if asked(args[i])), []), *bodies]
        scripts = [a for a in args if not a.startswith("-")]
        if scripts and not shell.guarded(scripts[:1]):
            texts.append(script_text(shell.here / scripts[0]))
        language = "shell" if not flag else "python" if verb.startswith("python") else "other"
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
                if why := run(text):
                    return why, ""
                if "<<" in flatten(text):  # a here-string or an inner heredoc is data the rules do not check
                    return "", found.group(0)
            elif named := (python_reaches(text, mention) if language == "python" else found.group(0)):
                return "", named
    return "", ""


def python_reaches(code: str, mention: re.Pattern[str]) -> str:
    """The first protected path Python ``code`` may open: one its text names where the name can go on to be used. A comment, a
    docstring, an argument of `print` and a side of a comparison only mention it. Code that does not parse is judged by its text."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        found = mention.search(code)
        return found.group(0) if found else ""
    nodes = list(ast.walk(tree))
    harmless = _only_mentioned(nodes)
    for node in nodes:
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)) and id(node) not in harmless:
            text = node.value if isinstance(node.value, str) else node.value.decode("utf-8", "replace")
            if found := mention.search(text):
                return found.group(0)
    return ""


def _only_mentioned(nodes: list[ast.AST]) -> set[int]:
    """The ids of the constants whose value goes nowhere."""
    names = {n.id for n in nodes if isinstance(n, ast.Name)} | {n.attr for n in nodes if isinstance(n, ast.Attribute)}
    printing = not names & REACHES_OUT and not any(_rebinds_print(n) for n in nodes)
    out: set[int] = set()
    for node in nodes:
        values: list[ast.expr] = []
        if isinstance(node, ast.Expr) and "__doc__" not in names:
            values = [node.value]
        elif isinstance(node, ast.Compare):
            values = [node.left, *node.comparators]
        elif printing and isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print":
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
