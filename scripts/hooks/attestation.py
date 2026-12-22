"""The commit message lines a second reviewer's attestation is read from, for `weakened-assertions` and `author-trailer`."""

from __future__ import annotations

import re

SECOND = re.compile(r"^Reviewed-by-second:[ \t]*([A-Za-z0-9][A-Za-z0-9_.-]*)", re.M)
AUTHOR = re.compile(r"^[ \t]*Author-agent:[ \t]*([A-Za-z0-9][A-Za-z0-9_.-]*)[ \t\r]*$", re.M | re.I)
COAUTHOR = re.compile(r"^Co-authored-by:[ \t]*(.+?)[ \t]*(?:<[^>]*>)?[ \t]*$", re.M | re.I)


def names_in(pattern: re.Pattern, text: str) -> set[str]:
    return {name.lower() for name in pattern.findall(text)}
