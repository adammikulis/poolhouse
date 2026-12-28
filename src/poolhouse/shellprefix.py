"""What stands in front of a command on a shell line and sets up its environment: ``NAME=value`` words, the options and assignments of
``env``, ``sudo`` and ``doas``, and the builtins that set variables. Every guard reads these here; nothing is run or expanded.
Standard library only: the hook scripts load it by file through `protectedwrites`."""

from __future__ import annotations

import re
import shlex
from collections.abc import Sequence
from typing import NamedTuple

__all__ = ["DECLARING", "OPTIONS", "Started", "assignments", "exported", "unwrap"]

ASSIGNMENT = re.compile(r"([A-Za-z_]\w*)(\+?)=(.*)", re.S)
DECLARING = frozenset({"export", "declare", "typeset", "readonly", "local"})
"""The builtins whose ``NAME=value`` words set variables of the shell."""


class _Options(NamedTuple):
    values: str
    """The short options that take a value."""
    flags: str | None
    """The short options that take none; None where any other letter is one."""
    long: dict[str, str]
    """The long options, each with the short option it stands for ("" for none)."""
    acts: dict[str, str]
    """What the value of a short option does: moves to a ``folder``, moves somewhere unreadable (``root``), sets the search ``path``
    or is ``split`` into more words."""


OPTIONS = {
    "env": _Options("uCSPa", "i0v", {
        "--ignore-environment": "i", "--null": "0", "--debug": "v", "--unset": "u", "--chdir": "C", "--split-string": "S",
        "--argv0": "a", "--block-signal": "", "--default-signal": "", "--ignore-signal": "", "--list-signal-handling": "",
        "--help": "", "--version": ""}, {"C": "folder", "P": "path", "S": "split"}),
    "sudo": _Options("ugChpCDRTUrt", None, {
        "--chdir": "D", "--chroot": "R", "--user": "u", "--group": "g", "--host": "h", "--prompt": "p", "--role": "r",
        "--type": "t", "--close-from": "C", "--command-timeout": "T", "--other-user": "U"}, {"D": "folder", "R": "root"}),
    "doas": _Options("auC", None, {}, {}),
}


class Started(NamedTuple):
    """What ``env``, ``sudo`` or ``doas`` starts: the command ``rest``, the ``variables`` set for it, the ``folder`` it is moved to
    (None when it is not, "" when that cannot be read), what about the options could not be read (``unread``) and whether ``env``
    took words of the command out of a string (``split``)."""

    rest: list[str]
    variables: list[tuple[str, str]]
    folder: str | None
    unread: list[str]
    split: bool = False


def _pair(hit: re.Match[str]) -> tuple[str, str]:
    return hit[1], f"${hit[1]}{hit[3]}" if hit[2] else hit[3]   # an appended value is what the shell makes of it


def assignments(words: Sequence[str]) -> tuple[list[tuple[str, str]], list[str]]:
    """The variables the ``NAME=value`` words in front of ``words`` set, and the command after them."""
    found: list[tuple[str, str]] = []
    while len(found) < len(words) and (hit := ASSIGNMENT.match(words[len(found)])):
        found.append(_pair(hit))
    return found, list(words[len(found):])


def unwrap(name: str, args: Sequence[str]) -> Started:
    """What ``name`` (``env``, ``sudo`` or ``doas``) given ``args`` starts, with the environment it gives it."""
    options = OPTIONS[name]
    words = list(args)
    variables: list[tuple[str, str]] = []
    moved: list[str] = []
    unread: list[str] = []
    reading, split = True, False

    def take(letter: str, value: str) -> None:
        nonlocal split
        act = options.acts.get(letter)
        if act == "folder":
            moved.append(value)
        elif act == "root":
            moved.append("")
        elif act == "path":
            variables.append(("PATH", value))
        elif act == "split":
            split = True
            try:
                words[:0] = shlex.split(re.sub(r"\\[_tnvfr]", " ", value))   # `env -S` reads these as blanks
            except ValueError:
                unread.append(f"{name} splits a string that cannot be read")

    while words:
        word = words[0]
        if reading and word.startswith("-"):
            words.pop(0)
            if word == "--":
                reading = False
            elif word.startswith("--"):
                key, equals, value = word.partition("=")
                known = [key] if key in options.long else [one for one in options.long if one.startswith(key)]
                if len(known) == 1:
                    letter = options.long[known[0]]
                    if letter and letter in options.values:
                        take(letter, value if equals else words.pop(0) if words else "")
                elif options.flags is not None:
                    unread.append(f"{name} is given an option that is not read ({key})")
            else:
                for at, letter in enumerate(word[1:], 1):
                    if letter in options.values:
                        take(letter, word[at + 1:] or (words.pop(0) if words else ""))
                        break
                    if options.flags is not None and letter not in options.flags:
                        unread.append(f"{name} is given an option that is not read (-{letter})")
        elif "=" in word and name != "doas":
            key, _, value = words.pop(0).partition("=")
            variables.append((key, value))
        else:
            break
    return Started(words, variables, moved[-1] if moved else None, unread, split)


def exported(words: Sequence[str]) -> list[tuple[str, str]]:
    """The variables a builtin of the shell sets: ``export NAME=value`` and its relatives, and ``printf -v NAME``. A word whose name
    a variable or substitution builds is given whole, as its own name."""
    name, args = (words[0], words[1:]) if words else ("", [])
    if name in DECLARING:
        return [_pair(hit) if (hit := ASSIGNMENT.match(word)) else (word, "?")
                for word in args if not word.startswith("-") and (ASSIGNMENT.match(word) or "$" in word or "`" in word)]
    if name == "printf" and args[:1] and args[0].startswith("-v"):
        return [(args[0][2:] or "".join(args[1:2]), "?")]
    return []
