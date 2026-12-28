#!/usr/bin/env python3
"""Rewrite the tree to the vocabulary of docs/glossary.md, and say where it still is not.

    scripts/nomenclature.py --dry-run          what would change, by category (writes nothing)
    scripts/nomenclature.py --tokens           every old word and what it becomes, with collisions
    scripts/nomenclature.py --apply            rewrite file contents and rename files, idempotently
    scripts/nomenclature.py --check            exit 1 while anything would still change

Words are the runs of letters, digits and underscores; each is cut at underscores and at camelCase
boundaries, so ``paired_fingerprints`` and ``PairingServer`` are found and ``repair`` and ``socketpair``
are not. A word named in OVERRIDES is replaced whole; otherwise each banned part is replaced by its entry
in STEMS with the case it had. PHRASES run first, for the places a word-by-word rewrite reads badly.
Files and words that stay are named in ``contracts/glossary-allowlist.toml``, each with its reason.
"""

from __future__ import annotations

import argparse
import collections
import fnmatch
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parent.parent
ALLOWLIST = ROOT / "contracts" / "glossary-allowlist.toml"
RULES = ROOT / "contracts" / "glossary-rules.toml"
PART = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+|_")
WORD = re.compile(r"[A-Za-z0-9_]+")
PROJECT_BOARD = re.compile(r"(?<![A-Za-z])[Pp]roject_?(board)", re.I)
KINDS = {".rs": "rust", ".py": "python", ".toml": "toml", ".md": "markdown", ".html": "html",
         ".json": "json", ".js": "javascript", ".css": "css", ".sh": "shell", ".java": "java"}


def load(path: Path) -> dict:
    """A TOML file of the vocabulary's data: its rules, or the allowlist."""
    return tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def tracked(root: Path = ROOT) -> list[str]:
    """Every file git tracks under ``root``, as paths from it."""
    out = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, text=True, check=False)
    if out.returncode:
        return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and ".git" not in p.parts)
    return [p for p in out.stdout.split("\0") if p and (root / p).is_file()]


def kind_of(path: str) -> str:
    """The language of a file, for the rules that read one language differently."""
    return KINDS.get(Path(path).suffix, "other")


def area_of(path: str) -> str:
    """Where a file lives, for the dry-run's grouping."""
    head = path.split("/")[0]
    if path.startswith("tests/") or "/tests/" in path:
        return "tests"
    return {"src": "src", "app": "app", "docs": "docs", "scripts": "scripts"}.get(head, "top" if "/" not in path else head)


def _strings(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value)


def _table(value: object) -> bool:
    return isinstance(value, dict) and all(isinstance(v, str) and v.strip() for v in value.values())


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _paths(value: object) -> bool:
    return _text(value) or (_strings(value) and bool(value))


def _boolean(value: object) -> bool:
    return type(value) is bool


def _entries(data: dict, name: str, fields: dict[str, Callable[[object], bool]], required: set[str]) -> None:
    rows = data.get(name, [])
    if not isinstance(rows, list):
        raise ValueError("Invalid vocabulary policy entries")
    for row in rows:
        if not isinstance(row, dict) or not required <= row.keys() or row.keys() - fields.keys():
            raise ValueError("Invalid vocabulary policy entry")
        for key, value in row.items():
            check = fields[key]
            if not check(value):
                raise ValueError("Invalid vocabulary policy value")


def policy(root: Path) -> tuple[dict, dict]:
    """Validated vocabulary data from the tree being checked."""
    data = []
    for name in ("glossary-rules.toml", "glossary-allowlist.toml"):
        path = root / "contracts" / name
        if path.is_symlink() or path.parent.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("Vocabulary policy must be a file inside the checked tree")
        try:
            data.append(tomllib.loads(path.read_text(encoding="utf-8")))
        except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
            raise ValueError("Missing or malformed vocabulary policy") from exc
    rules, allow = data
    names = {"stems", "kind_stems", "overrides", "literal", "phrase", "family", "near", "renames", "gate",
             "retired"}
    if rules.keys() - names or not {"family", "stems", "gate"} <= rules.keys():
        raise ValueError("Unknown or incomplete vocabulary rules")
    if allow.keys() - {"exclude", "allow", "token", "retired_allow"}:
        raise ValueError("Unknown vocabulary allowances")
    for key in ("stems", "overrides", "renames"):
        if not _table(rules.get(key, {})):
            raise ValueError("Invalid vocabulary replacement table")
    families = rules["family"]
    kinds = rules.get("kind_stems", {})
    if not isinstance(families, dict) or not families or not all(_strings(v) and v for v in families.values()):
        raise ValueError("Invalid vocabulary families")
    if not rules["stems"] or not isinstance(kinds, dict) or not all(_table(v) for v in kinds.values()):
        raise ValueError("Invalid vocabulary stems")
    near = rules.get("near", {})
    if not isinstance(near, dict) or not all(isinstance(v, dict) and {"words", "beside"} <= set(v) <= {"words", "beside", "line"}
                                             and _strings(v["words"]) and _strings(v["beside"])
                                             and _boolean(v.get("line", False)) for v in near.values()):
        raise ValueError("Invalid vocabulary neighboring words")
    _entries(rules, "literal", {"old": _text, "new": _text, "paths": _strings}, {"old", "new"})
    _entries(rules, "phrase", {"pattern": _text, "new": _text, "kinds": _strings,
                              "family": _text, "ignore_case": _boolean}, {"pattern", "new", "family"})
    _entries(rules, "gate", {"pattern": _text, "family": _text, "say": _text}, {"pattern", "family", "say"})
    if not rules["gate"]:
        raise ValueError("Missing vocabulary gates")
    _entries(rules, "retired", {"name": _text, "say": _text, "step": _text, "landed": _boolean, "words": _strings,
                                "pattern": _text, "paths": _strings}, {"name", "say", "step"})
    retired = rules.get("retired", [])
    if len({row["name"] for row in retired}) != len(retired) or any(("words" in row) == ("pattern" in row) for row in retired):
        raise ValueError("A retired word has one name and either words or a pattern")
    _entries(allow, "exclude", {"path": _text, "reason": _text}, {"path", "reason"})
    _entries(allow, "allow", {"path": _paths, "words": _strings, "reason": _text}, {"path", "words", "reason"})
    _entries(allow, "token", {"token": _text, "reason": _text}, {"token", "reason"})
    _entries(allow, "retired_allow", {"path": _paths, "names": _strings, "reason": _text}, {"path", "names", "reason"})
    known = set(families) | {row["family"] for row in rules["gate"]}
    if any(set(row["words"]) - known for row in allow.get("allow", [])):
        raise ValueError("Unknown vocabulary allowance family")
    if any(set(row["names"]) - {row["name"] for row in retired} for row in allow.get("retired_allow", [])):
        raise ValueError("Unknown retired word in an allowance")
    try:
        for row in rules.get("phrase", []) + rules["gate"] + [r for r in retired if "pattern" in r]:
            re.compile(row["pattern"])
    except re.error as exc:
        raise ValueError("Invalid vocabulary pattern") from exc
    return rules, allow


class Retired(NamedTuple):
    """A word or phrase the glossary retires: ``landed`` once the code and the documents no longer use it, until then counted by a budget."""

    name: str
    say: str
    step: str
    landed: bool
    words: frozenset[str]
    pattern: re.Pattern | None
    paths: tuple[str, ...]

    def uses(self, text: str) -> list[tuple[int, str]]:
        """``(line, found)`` for each use in ``text``."""
        if self.pattern is not None:
            return [(text.count("\n", 0, m.start()) + 1, m.group(0)) for m in self.pattern.finditer(text)]
        lowered = text.lower()
        if not any(word in lowered for word in self.words):
            return []
        return [(n, word) for n, line in enumerate(text.split("\n"), 1) if any(w in line.lower() for w in self.words)
                for found in WORD.findall(line) for word in [found] * sum(p.lower() in self.words for p in PART.findall(found))]


class Vocabulary:
    """The rules and the allowlist, loaded once, and the rewrite they describe."""

    def __init__(self, only: set[str] | None = None, *, root: Path = ROOT) -> None:
        rules, allow = policy(root)
        self.only = only
        self.stems: dict[str, str] = rules.get("stems", {})
        self.kind_stems: dict[str, dict[str, str]] = rules.get("kind_stems", {})
        self.overrides: dict[str, str] = rules.get("overrides", {})
        self.literals: list[tuple[str, str, tuple[str, ...]]] = [
            (r["old"], r["new"], tuple(r.get("paths", ()))) for r in rules.get("literal", [])]
        self.phrases = [(re.compile(r["pattern"], re.I if r.get("ignore_case", True) else 0), r["new"],
                         tuple(r.get("kinds", ())), r["family"]) for r in rules.get("phrase", [])]
        self.families: dict[str, str] = {w: f for f, ws in rules.get("family", {}).items() for w in ws}
        self.near: dict[str, frozenset[str]] = {word: frozenset(rule["beside"]) for rule in rules.get("near", {}).values()
                                                for word in rule["words"]}
        self.on_line: frozenset[str] = frozenset(word for rule in rules.get("near", {}).values() if rule.get("line", False)
                                                 for word in rule["words"])
        self.exclude = [(e["path"], e["reason"]) for e in allow.get("exclude", [])]
        self.allow = [(pattern, tuple(a["words"]), a["reason"]) for a in allow.get("allow", [])
                      for pattern in ([a["path"]] if isinstance(a["path"], str) else a["path"])]
        self.keep_tokens = {t["token"] for t in allow.get("token", [])}
        self.renames: dict[str, str] = rules.get("renames", {})
        self.gates = [(re.compile(g["pattern"], re.I), g["family"], g["say"]) for g in rules.get("gate", [])]
        self.retired = [Retired(r["name"], r["say"], r["step"], r.get("landed", False), frozenset(w.lower() for w in r.get("words", ())),
                                re.compile(r["pattern"], re.I) if "pattern" in r else None, tuple(r.get("paths", ())))
                        for r in rules.get("retired", [])]
        self.retired_allow = [(pattern, tuple(a["names"]), a["reason"]) for a in allow.get("retired_allow", [])
                              for pattern in ([a["path"]] if isinstance(a["path"], str) else a["path"])]

    def retired_hits(self, text: str, path: str, *, landed: bool) -> list[tuple[int, str, str]]:
        """Every use of a retired word in a file as ``(line, found, name)``, for the rules whose rename has (``landed``) or has not landed.

        A rule names ``words`` (parts of an identifier, cut as the rest of the vocabulary cuts them) or a ``pattern`` over a line, and
        may be limited to ``paths``; a use in a file the allowlist names for the rule does not count.
        """
        kept = {n for pattern, names, _ in self.retired_allow if fnmatch.fnmatch(path, pattern) for n in names}
        found: list[tuple[int, str, str]] = []
        for rule in self.retired:
            if rule.landed != landed or rule.name in kept:
                continue
            if rule.paths and not any(fnmatch.fnmatch(path, pattern) for pattern in rule.paths):
                continue
            found += [(n, word, rule.name) for n, word in rule.uses(text)]
        return sorted(found)

    def excluded(self, path: str) -> bool:
        """Whether the whole file is outside the vocabulary (history, vendored, third party)."""
        return any(fnmatch.fnmatch(path, pattern) for pattern, _ in self.exclude)

    def allowed(self, path: str) -> set[str]:
        """The families of word a file may keep, each with a reason in the allowlist."""
        kept = {w for pattern, words, _ in self.allow if fnmatch.fnmatch(path, pattern) for w in words}
        return kept | (set(self.families.values()) - self.only if self.only else set())

    def parts(self, word: str) -> list[str]:
        """The parts of one word: its snake_case and camelCase pieces."""
        return PART.findall(word)

    def family(self, part: str) -> str:
        """The family a part belongs to ('' when it is not a banned word)."""
        return self.families.get(part.lower(), "")

    def banned_parts(self, parts: list[str], around: frozenset[str] = frozenset()) -> list[str]:
        """The family of each part, '' for a part that is allowed: a word the rules name under ``near`` counts only
        beside one of its words, within three parts of the identifier or among the words ``around`` it on its line."""
        out = []
        for i, part in enumerate(parts):
            fam = self.family(part)
            beside = self.near.get(part.lower())
            if fam and beside is not None:
                close = {p.lower() for p in parts[max(0, i - 3):i + 4] if p != "_"}
                close |= around if part.lower() in self.on_line else frozenset()
                fam = fam if beside & close else ""
            out.append(fam)
        return out

    def new_word(self, word: str, keep: set[str], kind: str = "", around: frozenset[str] = frozenset()) -> str:
        """``word`` in the vocabulary; the same word when nothing in it is banned or allowed to stay."""
        if word in self.keep_tokens:
            return word
        if word in self.overrides and self.family_of_word(word, around) not in keep:
            return self.overrides[word]
        parts = self.parts(word)
        out = []
        for part, fam in zip(parts, self.banned_parts(parts, around), strict=True):
            if fam and fam not in keep and part.lower() in self.stems:
                out.append(carry_case(part, self.kind_stems.get(kind, {}).get(part.lower(), self.stems[part.lower()])))
            else:
                out.append(part)
        return PROJECT_BOARD.sub(lambda m: m.group(1).capitalize() if m.group(0)[0].isupper() else m.group(1),
                                 "".join(out)) if "board" in "".join(out).lower() else "".join(out)

    def needs_context(self, word: str) -> bool:
        """Whether a word holds a part that counts only beside another word, so its line must be read around it."""
        return any(part.lower() in self.on_line for part in self.parts(word))

    def family_of_word(self, word: str, around: frozenset[str] = frozenset()) -> str:
        """The first banned family a word holds, or '' (``around``: the words near it on its line)."""
        return next((f for f in self.banned_parts(self.parts(word), around) if f), "")

    def rewrite(self, text: str, path: str) -> tuple[str, collections.Counter]:
        """``text`` rewritten for the file at ``path``, and how many times each family changed it."""
        keep, kind = self.allowed(path), kind_of(path)
        hits: collections.Counter = collections.Counter()
        for old, new, paths in self.literals:
            if paths and not any(fnmatch.fnmatch(path, pattern) for pattern in paths):
                continue
            if old in text:
                hits["literal"] += text.count(old)
                text = text.replace(old, new)
        for pattern, new, kinds, family in self.phrases:
            if family in keep or (kinds and kind not in kinds):
                continue
            text, n = pattern.subn(lambda m, new=new: expand(m, new), text)
            if n:
                hits[family] += n

        def word(match: re.Match) -> str:
            old = match.group(0)
            around = near_words(text, match.start(), match.end()) if self.needs_context(old) else frozenset()
            new = self.new_word(old, keep, kind if plain_word(text, match) else "", around)
            if new != old:
                hits[self.family_of_word(old, around)] += 1
            return new

        return WORD.sub(word, text), hits

    def new_path(self, path: str) -> str:
        """``path`` with its own name in the vocabulary (a directory or file part renamed)."""
        if path in self.renames:
            return self.renames[path]
        keep = self.allowed(path)
        pieces = []
        for piece in path.split("/"):
            stem, dot, ext = piece.partition(".")
            pieces.append(WORD.sub(lambda m: self.new_word(m.group(0), keep), stem) + dot + ext)
        return "/".join(pieces)


    def findings(self, text: str, path: str) -> list[tuple[int, str, str]]:
        """What a file still says that the glossary bans, as ``(line, found, family)``.

        A word counts when it holds a banned part whose family the allowlist does not let this file keep
        and it is not an allowed token; a gate phrase counts when its family is not allowed here.
        """
        keep, found = self.allowed(path), []
        for n, line in enumerate(text.split("\n"), 1):
            for match in WORD.finditer(line):
                word = match.group(0)
                around = near_words(line, match.start(), match.end()) if self.needs_context(word) else frozenset()
                family = self.family_of_word(word, around)
                if family and family not in keep and word not in self.keep_tokens:
                    found.append((n, word, family))
            found += [(n, m.group(0), fam) for pattern, fam, _ in self.gates if fam not in keep
                      for m in pattern.finditer(line)]
        return found + self.retired_hits(text, path, landed=True)


def near_words(text: str, start: int, end: int) -> frozenset[str]:
    """The parts of the three words on each side of ``text[start:end]`` on its line, lower-cased, the word itself included."""
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    before = WORD.findall(text[line_start:start])[-3:]
    after = WORD.findall(text[end:line_end if line_end >= 0 else len(text)])[:3]
    return frozenset(part.lower() for word in (*before, text[start:end], *after) for part in PART.findall(word))


def plain_word(text: str, match: re.Match) -> bool:
    """Whether a word stands alone in prose, not as a part of a path, a command, an option or code."""
    before = text[match.start() - 1] if match.start() else " "
    after = text[match.end()] if match.end() < len(text) else " "
    ahead = text[match.end() + 1] if match.end() + 1 < len(text) else " "
    joined = before in "-_/." or after in "-_/" or (after == "." and ahead.isalnum())
    return not (joined or (before == "`" and after == "`") or len(PART.findall(match.group(0))) > 1)


def carry_case(old: str, new: str) -> str:
    """``new`` written the way ``old`` was: UPPER, Title or lower."""
    if old.isupper() and len(old) > 1:
        return new.upper()
    return new.capitalize() if old[:1].isupper() else new


def expand(match: re.Match, new: str) -> str:
    """A phrase's replacement, with the case of the match's first letter and its groups filled in."""
    out = match.expand(new)
    return out[:1].upper() + out[1:] if match.group(0)[:1].isupper() else out


def text_of(path: str, root: Path = ROOT) -> str | None:
    """A tracked file's text, or None for a file that is not UTF-8 text."""
    try:
        return (root / path).read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None


def plan(vocab: Vocabulary) -> tuple[dict[str, tuple[str, collections.Counter]], dict[str, str]]:
    """The content changes and the file renames the vocabulary calls for."""
    changes: dict[str, tuple[str, collections.Counter]] = {}
    moves: dict[str, str] = {}
    for path in tracked():
        text = None if vocab.excluded(path) else text_of(path)
        if text is not None:
            new, hits = vocab.rewrite(text, path)
            if new != text:
                changes[path] = (new, hits)
        target = vocab.new_path(path)
        if target != path:
            moves[path] = target
    return changes, moves


def report(changes: dict, moves: dict) -> None:
    """Print the plan by family and by area, then every file that would move."""
    by_family: collections.Counter = collections.Counter()
    by_area: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for path, (_, hits) in changes.items():
        for family, n in hits.items():
            by_family[family] += n
            by_area[area_of(path)][family] += n
    print(f"{len(changes)} files change, {len(moves)} files move")
    for family, n in by_family.most_common():
        print(f"  {family:10} {n:6}")
    for area, counts in sorted(by_area.items()):
        print(f"  {area:10} " + ", ".join(f"{f} {n}" for f, n in counts.most_common()))
    for old, new in sorted(moves.items()):
        print(f"  move {old} -> {new}")


def token_table(vocab: Vocabulary) -> dict[str, dict[str, int]]:
    """Every word the rules change, what it becomes, and how often it occurs."""
    table: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for path in tracked():
        text = text_of(path)
        if vocab.excluded(path) or text is None:
            continue
        keep = vocab.allowed(path)
        for old in WORD.findall(text):
            if vocab.family_of_word(old) or old in vocab.overrides:
                new = vocab.new_word(old, keep)
                if new != old:
                    table[old][new] += 1
    return {old: dict(c) for old, c in table.items()}


def collisions(vocab: Vocabulary, table: dict) -> list[tuple[str, str]]:
    """Pairs of ``(old, new)`` where ``new`` is already a word somewhere in the tree."""
    present = {w for path in tracked() if (t := text_of(path)) is not None for w in set(WORD.findall(t))}
    return sorted((old, new) for old, news in table.items() for new in news if new in present and new != old)


def show(changes: dict) -> None:
    """Print each changed line as before and after, for the review of a rewrite."""
    for path, (text, _) in sorted(changes.items()):
        old = (text_of(path) or "").split("\n")
        for n, (a, b) in enumerate(zip(old, text.split("\n"), strict=False), 1):
            if a != b:
                print(f"{path}:{n}\n  - {a.strip()[:220]}\n  + {b.strip()[:220]}")


def apply(changes: dict, moves: dict) -> None:
    """Write the new contents, then move the files with git so history follows them."""
    for path, (text, _) in changes.items():
        (ROOT / path).write_text(text, encoding="utf-8")
    clash = [new for old, new in moves.items() if (ROOT / new).exists() and new not in moves]
    if clash:
        raise SystemExit(f"a file already has the new name: {clash}")
    for old, new in moves.items():
        (ROOT / new).parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "mv", old, new], cwd=ROOT, check=True)


def main(argv: list[str] | None = None) -> int:
    """Run the mode named on the command line; returns the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    for name in ("dry-run", "tokens", "apply", "check", "show"):
        mode.add_argument(f"--{name}", action="store_true")
    parser.add_argument("--only", default="", help="comma-separated families to rewrite (default: all)")
    args = parser.parse_args(argv)
    vocab = Vocabulary(set(filter(None, args.only.split(","))) or None)
    if args.tokens:
        table = token_table(vocab)
        for old, news in sorted(table.items()):
            print(f"{sum(news.values()):5} {old} -> {', '.join(news)}")
        for old, new in collisions(vocab, table):
            print(f"COLLISION {old} -> {new} already exists")
        return 0
    changes, moves = plan(vocab)
    if args.show:
        show(changes)
        return 0
    if args.apply:
        apply(changes, moves)
        return 0
    report(changes, moves)
    return 1 if args.check and (changes or moves) else 0


if __name__ == "__main__":
    sys.exit(main())
