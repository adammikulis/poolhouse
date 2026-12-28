"""Fleet page components and their shared script modules."""

from __future__ import annotations

from collections.abc import Sequence
from html import escape
from pathlib import Path

from poolhouse.ui import Component, assemble, load

from . import notice_copy, vocabulary
from .releases import REPO
from .updates import current_version

WEB = Path(__file__).parent / "web"
COMPONENTS_DIR = WEB / "components"
#: the page, in the order the elements wire themselves up
COMPONENTS = ("fleet-model", "vocabulary-model", "fleet-nav", "sign-in", "launch-needed", "startup-models", "pool-actions", "first-run", "fleet-benchmark", "pool-view",
              "output-token-slider", "chat-stream", "chat-markdown", "job-panel", "chat-view", "board-view", "projects-view", "wired-memory", "feature-flags", "models-library", "model-browser", "models-view", "theme-editor", "vocabulary-settings", "settings-view", "fit-model", "fit-view",
              "fit-charts", "rates-view", "telemetry-view",
              "workspace-jobs", "history-view", "jobs-view", "agent-jobs-view", "schedule-view", "data-import", "data-discover", "data-view", "knowledge-view",
              "studio-styles", "studio-model", "studio-persistence", "studio-bindings", "studio-editor", "studio-sweeps", "studio-targets", "studio-setup", "studio-managed", "studio-live", "studio-delivery", "studio-webhook", "studio-producer", "studio-records", "studio-branches", "studio-groups", "studio-runs", "studio-sharing", "studio-nodes", "studio-insertion", "studio-placement", "studio-canvas", "studio-view", "training-view", "tools-view", "benchmarks-view", "gym-scene-controls",
              "gym-drone-camera", "gym-scene", "gym-recordings",
              "gym-world-options", "gym-model-options", "gym-view", "close-sheet")
MODULES = {"chat-preview": frozenset({"chat-view"}),
           "qr-code": frozenset({"pool-actions"}),
           "chat-create": frozenset({"chat-view"}),
           "chat-discovery": frozenset({"chat-view"}),
           "chat-turns": frozenset({"chat-view"}),
           "model-start-options": frozenset({"chat-view", "models-library"}),
           "studio-header": frozenset({"studio-view"}),
           "gym-controller": frozenset({"gym-view"}),
           "studio-record-fields": frozenset({"studio-model"}),
           "settings-state": frozenset({"settings-view"}),
           "data-preview": frozenset({"data-discover", "data-view"}),
           "data-studio": frozenset({"data-view"}),
           "studio-n8n": frozenset({"studio-editor", "studio-view"}),
           "job-publishing": frozenset({"jobs-view"}),
           "job-review-quality": frozenset({"jobs-view"}),
           "gym-drone-geometry": frozenset({"gym-scene"}),
           "chat-model-picker": frozenset({"chat-view"}),
           "chat-runtime": frozenset({"chat-view", "settings-view"}),
           "chat-coding": frozenset({"chat-view"}), "workspace-model": frozenset({
    "job-panel",
    "workspace-jobs", "history-view", "jobs-view", "agent-jobs-view", "schedule-view", "data-view", "knowledge-view", "studio-styles", "studio-model", "studio-persistence", "studio-bindings", "studio-editor", "studio-sweeps", "studio-targets", "studio-setup", "studio-managed", "studio-live", "studio-delivery", "studio-webhook", "studio-producer", "studio-records", "studio-branches", "studio-groups", "studio-runs", "studio-sharing", "studio-nodes", "studio-insertion", "studio-placement", "studio-canvas", "studio-view", "training-view", "tools-view", "benchmarks-view",
    "gym-world-options", "gym-recordings", "gym-model-options", "gym-view",
})}
#: components from the experimental layer; a build without their files leaves them out
EXPERIMENTAL = frozenset({"gym-scene-controls", "gym-drone-camera", "gym-scene", "gym-recordings", "gym-world-options",
                          "gym-model-options", "gym-view", "gym-drone-geometry", "benchmarks-view", "fleet-benchmark",
                          "training-view"})
#: the fit screen on its own, for a machine running no daemon
FIT_ONLY = ("fleet-model", "fit-model", "fit-view", "fit-charts", "rates-view",
            "telemetry-view")


def _absent(part: str | Component) -> bool:
    return not isinstance(part, Component) and part in EXPERIMENTAL and not (COMPONENTS_DIR / f"{part}.html").is_file()


def components(names: Sequence[str | Component] = COMPONENTS) -> list[Component]:
    """Return page components with shared modules inserted before their consumers."""
    parts = [part if isinstance(part, Component) else load(COMPONENTS_DIR, [part])[0]
             for part in names if not _absent(part)]
    present = {part.name for part in parts}
    for module, consumers in MODULES.items():
        if module in present:
            continue
        index = next((index for index, part in enumerate(parts) if part.name in consumers), None)
        if index is not None:
            parts.insert(index, load(COMPONENTS_DIR, [module])[0])
    return parts



def _notice(*, app: bool, measures: bool) -> tuple[str, str]:
    """The experimental notice as ``(above the page, in the footer)``: the app fills the window, so there it opens from the footer;
    the measurement screen shown alone carries it outright."""
    if not measures:
        return "", ""
    title = escape(notice_copy.TITLE)
    text = "".join(f"<p>{escape(line)}</p>" for line in notice_copy.PARAGRAPHS) \
        + f'<a href="{escape(f"https://github.com/{REPO}/issues")}" target="_blank" rel="noopener noreferrer">Report bugs on GitHub</a>'
    if app:
        return "", f'<details class="experimental-note"><summary>{title}</summary><div class="card">{text}</div></details>'
    return f'<aside class="card wide calculation-notice" aria-label="Experimental software"><h1>{title}</h1>{text}</aside>', ""


def render(parts: Sequence[str | Component] = COMPONENTS) -> str:
    """The whole page, as one string."""
    shell = (WEB / "shell.html").read_text(encoding="utf-8")
    for name in sorted(EXPERIMENTAL):
        if _absent(name):
            shell = shell.replace(f"<{name}></{name}>", "")
    names = {part.name if isinstance(part, Component) else part for part in parts}
    above, footer = _notice(app="fleet-nav" in names, measures="fit-view" in names)
    shell = shell.replace("__CALCULATION_NOTICE__", above).replace("__FOOTER_NOTICE__", footer)
    shell = shell.replace("__RUNNING_VERSION__", escape(current_version() or "version unavailable"))
    page = assemble(shell, components(parts))
    return page.replace("__VOCABULARY_DATA__", vocabulary.payload()).replace("__VOCAB__", vocabulary.default_vocabulary())
