"""What 'auto' in a server spec means: the draft head and the vision projector shipped with a model, the speculation a head asks for,
the chat template beside it and the context YaRN needs."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from poolhouse import home, hub
from poolhouse.hub import naming
from poolhouse.log import warn
from poolhouse.serve import chat_template, projector
from poolhouse.serve.backend import LlamaServerBackend, ServerSpec
from poolhouse.serve.binary import BinaryNotFound

if TYPE_CHECKING:
    from poolhouse.serve.manager import ServerManager

__all__ = ["Resolved", "alongside", "drafted", "resolve_spec"]


@dataclass(frozen=True, slots=True)
class Resolved:
    """A spec with 'auto' answered, and a line per thing that was worked out."""

    spec: ServerSpec
    notes: tuple[str, ...]


def alongside(model: str, asked: str, prefix: str, *, best: bool = False) -> str:
    """A file shipped with ``model`` whose name starts with ``prefix``, resolving 'auto'.

    An `hf:` reference is asked of the Hub; a local path is answered by looking in the
    model's own directory. ``best`` picks the most precise of several, which is what a
    vision projector wants and what alphabetical order gets wrong: `mmproj-BF16` beats
    `mmproj-F32` on the letter B.
    """
    if asked.lower() != "auto":
        return asked
    from poolhouse.hub import _precision, beside

    reference = str(model)
    if reference.startswith("hf:"):
        return beside("/".join(reference[3:].split("/")[:2]), prefix, best=best)
    # A Hub cache keeps one folder per revision, and a sharded download puts the weights in
    # a per-quantisation subfolder with the projector at the revision's root. A projector
    # comes from the model's own revision; a draft head from any revision.
    where = home.expand(reference).parent
    places: list[tuple[Path, str]] = [(where, f"{prefix}*.gguf"),
                                      (where.parent, f"{prefix}*.gguf")]
    revision = next((each for each in (where, *where.parents) if each.parent.name == "snapshots"), None)
    if revision is not None:
        places.append((revision, f"**/{prefix}*.gguf") if prefix.startswith("mmproj")
                      else (revision.parent, f"*/**/{prefix}*.gguf"))
    for here, pattern in places:
        found = sorted(each for each in here.glob(pattern) if each.is_file())   # a link whose bytes are gone is no file
        if prefix.startswith("mmproj") and found:   # a projector is another model's unless its name, or the one model beside it, says so
            shelf = revision.rglob("*.gguf") if revision else [*where.glob("*.gguf"), *here.glob("*.gguf")]
            names = [each.name for each in shelf]
            found = [each for each in found if naming.projector_fits(each.name, reference, names)]
        if found:
            return str(min(found, key=lambda f: _precision(f.name)) if best else found[0])
    return ""


def drafted(model: str, asked: str, *, borrows: bool | None = None,
            binary: str | Path | None = None) -> str:
    """The draft head to serve with ``model``, resolving 'auto'.

    'auto' is `hub.choose_head`'s decision for ``binary`` (``None``: the one `find_binary`
    would pick), and its reason is written to stderr. ``borrows`` overrides what the binary
    says. A head is named by the method it implements -- `mtp-`, `eagle3-` -- and
    `hub.spec_for` reads which `--spec-type` it needs.
    """
    if asked.lower() != "auto":
        return asked
    chosen = hub.choose_head(model, binary=binary, borrows=borrows)
    warn(f"draft head: {chosen.path or 'none'} -- {chosen.why}")
    return chosen.path


def _head_for(spec: ServerSpec, manager: ServerManager) -> tuple[str, list[str]]:
    """The draft head 'auto' picks for ``spec``, and the lines saying why."""
    # The chooser is told which binary will serve: a head that borrows its target's
    # embeddings loads only under a named fork build.
    try:
        binary = manager.backend.binary
    except (BinaryNotFound, OSError):
        binary = None
    chosen = hub.choose_head(str(spec.model), binary=binary)
    build_said = "a fork build" if chosen.borrows else "mainline"
    notes = [f"draft head: {chosen.path} -- {chosen.why} (serving with {build_said})"
             if chosen.path else f"no draft head served -- {chosen.why}"]
    if chosen.note:
        hint = "" if chosen.borrows or chosen.path else " Serve with --build NAME to use one."
        notes.append(f"  {chosen.note}{hint}")
    return chosen.path, notes


def resolve_spec(spec: ServerSpec, *, manager: ServerManager) -> Resolved:
    """``spec`` with 'auto' answered for the draft head and the vision projector, the
    speculation kind read off the head, and the context YaRN would need."""
    notes: list[str] = []
    draft = str(spec.draft or "")
    if draft.lower() == "auto":
        draft, said = _head_for(spec, manager)
        notes += said
    asked_mmproj = str(spec.mmproj or "")
    if asked_mmproj.lower() == projector.NONE:
        spec, asked_mmproj = replace(spec, mmproj=None, vision=False), ""
    seeing = alongside(str(spec.model), asked_mmproj, "mmproj-", best=True)
    # A head implements one method and says which in its name.
    kind = str(spec.spec_type or "")
    if draft and not kind:
        from poolhouse.hub import spec_for

        kind = spec_for(draft)
    if asked_mmproj.lower() == "auto" and not seeing:
        notes.append("no vision projector is shipped beside that model; it will not read "
                     "pictures")
    template = spec.chat_template_file or chat_template.written_beside(str(spec.model))
    if template and not spec.chat_template_file:
        notes.append("using a chat template that renders later system messages")
    spec = replace(spec, draft=draft or None, mmproj=seeing or None, spec_type=kind,
                   chat_template_file=template)
    spec, yarn_said = LlamaServerBackend.resolved_context(spec)
    if yarn_said:
        notes.append(yarn_said)
    return Resolved(spec, tuple(notes))
