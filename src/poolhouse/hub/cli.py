"""``poolhouse models``: find a model on the Hub, read its card, print its layout and say what was uploaded since."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from poolhouse import hub, optional
from poolhouse.hub import publishers, remote, uploads
from poolhouse.log import say, warn
from poolhouse.serve.tensors import resident_bytes
from poolhouse.units import human_bytes


def _head_lines(repo: str) -> list[str]:
    """What `poolhouse models files` says about a draft head: that one exists, what its
    README warns, and what `choose_head` would serve through the default build and through
    each named build on this machine.

    This listing never serves anything, so the head is named even when every build here
    would withhold it -- ``borrows=True`` -- and the per-build lines say who would.
    """
    from poolhouse.serve.binary import BinaryNotFound, find_binary, named_builds

    shown = hub.choose_head(hub.ref(repo), binary=None, borrows=True)
    if not shown.path:
        return []
    out = [f"draft head shipped with it: {shown.path}"]
    if shown.note:
        out.append(f"  {shown.note}")
    builds: list[tuple[str, Path | None]] = []
    try:
        builds.append(("this build", find_binary()))
    except BinaryNotFound as exc:
        out.append(f"  this build: {exc}")
    builds += [(f"--build {name}", binary) for name, binary in named_builds()]
    for label, binary in builds:
        one = hub.choose_head(hub.ref(repo), binary=binary)
        kind = "fork" if one.borrows else "mainline"
        said = f"{one.path} ({one.why})" if one.path else one.why
        out.append(f"  {label} ({kind}): {said}")
    return out


def _parser(extend: Callable[[Any], None] | None = None) -> argparse.ArgumentParser:
    """``poolhouse models``' parser: find, files, card, layout, check, and what ``extend``
    adds to its subcommands."""
    ap = argparse.ArgumentParser(
        prog="poolhouse models",
        description="Find a model that is newer than anything you remember, and serve it.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    look = sub.add_parser("find", help="repositories matching some words")
    look.add_argument("words", nargs="+", help="e.g. gemma-4 E4B")
    look.add_argument("--prefer", default=",".join(publishers.ORDER),
                      help="publishers to rank first, comma separated; '' ranks by downloads alone (default: %(default)s)")
    look.add_argument("--all", action="store_true", help="not only GGUF repositories")
    look.add_argument("--max-size", type=float, default=0, help="largest build, in GB")
    look.add_argument("--quant", default="", help="only builds of this quantisation, such as Q4_K_M")
    look.add_argument("--limit", type=int, default=12)
    look.add_argument("--json", action="store_true", help="print JSON")

    what = sub.add_parser("files", help="what is in one repository, and how to serve each")
    what.add_argument("repo", help="owner/name")
    what.add_argument("--ending", default=".gguf")
    what.add_argument("--every", action="store_true",
                      help="one line per file rather than per build; a sharded model is "
                           "forty lines this way and its totals are what you wanted")

    said = sub.add_parser("card", help="what a model's own card asks for -- sampler settings "
                                       "first, because those are what get guessed at")
    said.add_argument("repo", help="owner/name")
    said.add_argument("--full", action="store_true", help="print the whole card as well")

    shape = sub.add_parser("layout", help="the attention layout off a GGUF header: which "
                                          "layers hold a full cache, slide, recur or share "
                                          "it, plus experts, indexers and lookup tables")
    shape.add_argument("model", help="a path, an hf: reference already fetched, or a file "
                                     "name copied from `files`")
    shape.add_argument("--json", action="store_true", help="the same as JSON")
    watched = sub.add_parser("check", help="what Unsloth has uploaded for the models here, from the daily check; "
                                             "nothing is downloaded")
    on = watched.add_mutually_exclusive_group()
    on.add_argument("--on", dest="switch", action="store_const", const=True, help="check once a day while Poolhouse runs (the default)")
    on.add_argument("--off", dest="switch", action="store_const", const=False, help="stop checking and hide what was found")
    watched.add_argument("--now", action="store_true", help="check now, posting no workspace notice")
    if extend:
        extend(sub)
    return ap


def _check(args) -> int:
    """``poolhouse models check``: the switch of the daily upload check and what it found."""
    if args.switch is not None:
        uploads.switch(args.switch)
    if args.now:
        uploads.check()
    say(f"daily check of downloaded {uploads.PUBLISHER}/* repositories: {'on' if uploads.enabled() else 'off'}")
    for change in uploads.current():
        say(change["text"])
    return 0


def _layout(args) -> int:
    """``poolhouse models layout``: the attention layout off a GGUF header."""
    import struct

    from poolhouse.serve.layout import layout, render

    named = str(hub.located(args.model) or args.model)
    if named.startswith("hf:"):
        named = str(hub.fetch(named))
    try:
        shape = layout(named)
    except (OSError, ValueError, struct.error) as exc:
        warn(f"error: cannot read {args.model}: {exc}")
        return 2
    say(shape.to_json() if args.json else render(shape))
    return 0


def _find(args) -> int:
    """``poolhouse models find``: repositories matching some words, with the builds each holds."""
    prefer = tuple(p.strip() for p in args.prefer.split(",") if p.strip())
    found = hub.search(" ".join(args.words), hub.Filters(max_bytes=int(args.max_size * 1e9), quant=args.quant,
                                                         limit=args.limit, prefer=prefer, gguf=not args.all))
    if args.json:
        say(json.dumps([{"id": r.id, "downloads": r.downloads, "gated": r.gated,
                         "builds": [{"build": b, "bytes": s, "shards": n, "quantization": q} for b, s, n, q in r.builds()]}
                        for r in found], indent=2))
        return 0
    if not found:
        warn("nothing matched")
        return 1
    for one in found:
        say(f"{one.downloads:>10}  {one.id}" + ("  (gated)" if one.gated else ""))
        for build, size, shards, quant in one.builds()[:6]:
            say(f"{'':>12}{human_bytes(size):>8}  {quant or '-':8} {build}" + (f"  {shards} shards" if shards > 1 else ""))
    say(f"\npoolhouse models files {found[0].id}")
    return 0


def _card(args) -> int:
    """``poolhouse models card``: the sampler settings a model's own card asks for."""
    text = hub.card(args.repo)
    asked = hub.advice(text)
    if asked:
        say(f"{args.repo} asks for:")
        for name, value in asked.items():
            say(f"  {name:16} {value:g}")
        flags = " ".join(f"--{n.replace('_', '-')} {v:g}" for n, v in asked.items()
                         if n in ("temperature", "top_p", "top_k", "min_p"))
        run = optional.command("poolhouse.bench", f"run {flags}")
        if run:
            say(f"\n{run}")
    else:
        say(f"{args.repo}'s card names no sampler settings. That is an answer: "
            f"nobody has chosen one, so the caller's default stands.")
    if args.full:
        say("\n" + text)
    return 0


def _builds(repo: str, ending: str, listing: list[tuple[str, int]]) -> None:
    """One line per build: its total, whether it fits here, whether it is downloaded and whether what is here differs
    from what the repository serves now.

    What must fit is the build less its gathered lookup table, which a server reads from disk. Only a downloaded build's header says how
    big that table is, so a build that is not here and fits only without one says so."""
    fits = hub.room()
    mine = hub.on_disk()
    if fits:
        say(f"this machine can serve about {human_bytes(fits)}\n")
    here = {path.name: path for path in reversed(hub.weight_paths())}
    served = {name: (size, shards, dict(hub.build_files(repo, name, ending))) for name, size, shards in hub.builds(repo, ending=ending)}
    rows = [(name, size, shards, sorted(files)) for name, (size, shards, files) in served.items()]
    unlike = _unlike(repo, {name: files for name, (_size, _shards, files) in served.items()}, mine, here)
    tables = {name: size - resident_bytes(size, here[files[0]]) for name, size, shards, files in rows
              if files and sum(f in mine and f in here for f in files) >= shards}
    known = max(tables.values(), default=0)
    limit = fits * 0.95
    for name, size, shards, files in rows:
        downloaded = sum(1 for f in files if f in mine)
        table = tables.get(name, 0)
        if not fits:
            mark = ""
        elif size < limit:
            mark = "  fits"
        elif size - table < limit:
            mark = f"  fits ({human_bytes(table)} lookup table read from disk)"
        elif not downloaded and size - known < limit:
            mark = f"  may fit: needs a lookup table read from disk, {human_bytes(known)} in a downloaded build"
        else:
            mark = "  TOO BIG"
        if downloaded:
            state = "ON THIS MACHINE" if downloaded >= shards else f"{downloaded}/{shards} downloaded"
            if other := unlike.get(name):
                counted = f"{len(other)} of {shards} files; " if shards > 1 else ""
                state += f", DIFFERS from the repository ({counted}{other[0]})"
            mark = f"  {state}{mark}"
        many = f"  {shards} shards" if shards > 1 else ""
        # IQ builds decode through lookup tables Metal runs slowly: on a Mac the
        # smaller IQ file was the slower model (README, "What this measured")
        slow = "  IQ: served with a warning on Metal, measure it against a K-quant" if hub.iq_on_metal(name) else ""
        say(f"{human_bytes(size):>8}  {name}{many}{mark}{slow}")
    for name, size in listing:
        if hub.aside(name):
            say(f"{human_bytes(size):>8}  {hub.ref(repo, name)}  (alongside)")
    if unlike:
        say(f"\nDIFFERS: `poolhouse models pull hf:{repo}/<file>` downloads what the repository serves now.")
    say(f"\npoolhouse models files {repo} --every  for individual files")


def _unlike(repo: str, served: dict[str, dict[str, int]], mine: dict[str, int], here: dict[str, Path]) -> dict[str, list[str]]:
    """Per build, what `uploads.difference` says of each file held here that is not the bytes the repository serves now."""
    listed: list[remote.RemoteFile] | None = None
    out: dict[str, list[str]] = {}
    for build, files in served.items():
        for name, size in sorted(files.items()):
            if name not in mine:
                continue

            def digests(name: str = name) -> set[str]:
                nonlocal listed
                listed = remote.listing(repo) if listed is None else listed
                return {digest for one in listed if one.name == name for digest in (one.sha256, one.oid)}

            if detail := uploads.difference(here.get(name), mine[name], size, digests):
                out.setdefault(build, []).append(f"{name}: {detail}")
    return out


def _files(args) -> int:
    """``poolhouse models files``: what a repository holds, by build or file by file."""
    listing = hub.files(args.repo, ending=args.ending)
    if not listing:
        warn(f"no {args.ending} in {args.repo}")
        return 1
    if not args.every:
        _builds(args.repo, args.ending, listing)
        for line in _head_lines(args.repo):
            say(line)
        return 0
    for name, size in listing:
        note = "  (alongside)" if hub.aside(name) else ""
        say(f"{human_bytes(size):>8}  {hub.ref(args.repo, name)}{note}")
    lines = _head_lines(args.repo)
    if lines:
        say("")
    for line in lines:
        say(line)
    return 0


def main(argv: list[str] | None = None, extend: Callable[[Any], None] | None = None,
         more: dict[str, Callable[[Any], int]] | None = None) -> int:
    """``poolhouse models`` -- find a model on the Hub and print how to serve it. ``extend``
    adds subcommands to the parser and ``more`` maps each to its function."""
    args = _parser(extend).parse_args(argv)
    ran = {"layout": _layout, "find": _find, "card": _card, "files": _files, "check": _check, **(more or {})}[args.cmd]
    try:
        return ran(args)
    except Exception as exc:  # noqa: BLE001 - the Hub is somebody else's machine
        warn(f"error: {type(exc).__name__}: {exc}")
        return 2
