"""Which package may import which.

The layers are core, model, graph, machine, tools, and experimental (the red-team harness, the
gym, the bench, the world, the draft tool, training, the GGUF tools, the shared fakes, reading
documents and sites into a graph, the array backend, the vision tools and the tools that drive
the rest, none of which ships in the wheel; the gym's and the training's files in ``fleet`` count
as theirs, and the graph's answering, community, tidying and tensor files count as
``graph_extras``). Release code reaches an
experimental module by name through ``poolhouse.optional`` and works when it is absent. A package
may import a package in a lower layer, and one in its own layer as long as the other does not
import it back.
``KNOWN`` lists the edges that break that today; it may only shrink.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ROOT = REPO / "src" / "poolhouse"

LAYERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("core", ("accountroots", "activity", "asked", "modelid", "kdf", "lazy", "tolerant", "coding_apply", "coding_policy", "coding_workspace", "coding_workspace_state", "agent_dependency", "agent_hooks", "asking", "authority", "session_identity", "briefing", "checks", "command", "command_capture", "contracts", "credentials", "daily_checks", "data",
              "darwin_group", "owned_process", "process_work", "owned_windows", "owned_winlaunch", "entities", "errors", "extraction", "files", "files_windows", "folders", "gate", "geo", "gitstate", "hangup",
              "harness_files", "home", "hook_bootstrap", "hook_diagnostics", "hookcheck", "http", "httpguard", "installed", "interventions", "features", "jobfile", "jobs", "json_objects", "jsonl", "keystore", "keystore_guard", "kvtype", "lan", "leasetable", "limits",
              "runtime", "runtime_age", "runtime_launchers", "runtime_git", "runtime_inputs", "runtime_bridges", "runtime_identity", "app_bundle", "macho", "node_signing", "disclaim",
              "lock", "ownership", "log", "loopback_window", "pinned", "provision", "native_libs", "macauth", "maintenance", "maintenance_windows", "sealing",
              "markup", "sandbox",
              "branches", "backlog_ledger", "deciders", "agent_job_record","agent_job_testrun", "desktop", "devbranch", "leftovers", "media", "messages", "net", "node_health", "node_pool", "optional", "pathlook", "paths", "platform", "safenames", "redact", "sentinel",
              "real_machine", "records", "caller", "private_path", "private_counters", "process_facts", "procscan", "protectedmentions", "protectedstate", "protectedwrites", "safelaunch", "safetext", "scopedflag", "secretpaths", "shellcalls", "shellprefix",
              "schedule_record", "serverkeys", "spawned",
              "studio_launch", "testentry", "subscribers", "taint", "telemetry", "tool_schema", "trees", "ui", "unix_socket", "units", "win32", "windows_private", "worktreerules")),
    ("model", ("client", "decide", "hub", "spec", "speech")),
    ("graph", ("graph",)),
    ("machine", ("fleet", "serve", "setup", "studio")),
    ("tools", ("core", "coordination", "agent", "chat", "chatpolicy", "claude", "cli", "codex", "codex_install", "coding", "coding_actions", "decide_cli", "doctor", "isolation", "pi_tools",
               "backlog", "backlog_check", "backlog_cli", "backlog_keep", "backlog_land", "backlog_run", "tidy", "keeping", "agent_devices", "phone_approvals", "agent_job_memory", "agent_jobs", "job_cli", "agent_job_steer", "agent_job_lead", "agent_job_queue", "agent_job_candidate", "agent_job_grade", "agent_job_notices", "agent_job_passes", "agent_job_recorder", "agent_job_refusals", "agent_job_resume", "agent_job_review", "agent_job_run", "agent_job_shell", "agent_job_stream", "agent_job_timeline", "agent_job_tree", "member_model", "do", "guard", "guest", "harness", "harnessid", "harnessing", "harnesshook", "harnesspolicy", "inplace", "lead_bridge", "lead_mcp", "mcp","memory", "reputation", "roles", "rules",
               "api", "schedule", "testfarm", "test_cli", "workspace", "pi", "opencode", "opencode_install", "pinned_tool", "harness_js", "features_cli", "board", "node_app", "device_host", "device_setup", "node_binary", "node_handover", "node_build", "node_join", "node_join_check", "pool_cli", "node_key", "node_launch", "pool_tailscale", "node_permission", "node_supervise", "build_update", "runtime_board", "runtime_checkout_env", "runtime_cli", "runtime_coalesce", "runtime_deploy", "runtime_host", "strays", "runtime_retire", "runtime_source", "runtime_store", "runtime_trust", "runtime_unmerged")),
    ("experimental", ("backend", "bench", "datasheet", "draft", "gguf", "gym", "ingest", "redteam", "scrape", "sources", "surface",
                      "testing", "train", "vision", "walk", "web", "world")),
)

EXPERIMENTAL = dict(LAYERS)["experimental"]
GRAPH_EXTRAS = ("absorbing", "answers", "community", "conversation", "dag", "data", "grammar", "hygiene", "judging", "looking",
                "merging", "message", "names", "prompts", "relations", "replies", "route", "smoothing", "tensors", "tidy", "tree",
                "verdicts")
"""Files of ``graph`` that are experimental: ``graph_extras`` is the name the layer test gives them."""
EXPERIMENTAL_FILES = (*(f"src/poolhouse/graph/{name}.py" for name in GRAPH_EXTRAS), "src/poolhouse/fleet/gym_*.py", "src/poolhouse/fleet/train_*.py",
                      "src/poolhouse/fleet/web/components/gym-*.html",
                      "src/poolhouse/fleet/web/components/benchmarks-view.html",
                      "src/poolhouse/fleet/web/components/fleet-benchmark.html",
                      "src/poolhouse/fleet/web/components/training-view.html")

RANK = {package: height for height, (_, packages) in enumerate(LAYERS)
        for package in packages}
RANK["graph_extras"] = RANK["bench"]

KNOWN = {
    ("fleet", "coding_actions"),
    ("fleet", "serve"),
    ("graph", "serve"),
    ("hub", "serve"),
    ("serve", "fleet"),
    ("serve", "setup"),
    ("setup", "serve"),
}


def _package_of_file(path: Path) -> str:
    parts = path.relative_to(ROOT).parts
    if parts[:1] == ("fleet",) and path.match("gym_*.py"):
        return "gym"
    if parts[:1] == ("fleet",) and path.match("train_*.py"):
        return "train"
    if parts[:1] == ("graph",) and len(parts) == 2 and path.stem in GRAPH_EXTRAS:
        return "graph_extras"
    return parts[0][:-3] if len(parts) == 1 else parts[0]


def _package_of_module(name: str) -> str | None:
    parts = name.split(".")
    if parts[1:2] == ["graph"] and parts[2:3] and parts[2] in GRAPH_EXTRAS:
        return "graph_extras"
    return parts[1] if len(parts) > 1 else None


def _imports() -> dict[tuple[str, str], set[str]]:
    """Every ``poolhouse`` import in the tree, keyed by (importer, imported) package."""
    found: dict[tuple[str, str], set[str]] = {}
    for path in sorted(ROOT.rglob("*.py")):
        if path == ROOT / "__init__.py":
            continue
        source = _package_of_file(path)
        where = str(path.relative_to(REPO))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), str(path))):
            named: list[str] = []
            if isinstance(node, ast.Import):
                named = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                module = node.module or ""
                named = [module]
                if module in ("poolhouse", "poolhouse.graph"):
                    named += [f"{module}.{alias.name}" for alias in node.names]
            for name in named:
                if name != "poolhouse" and not name.startswith("poolhouse."):
                    continue
                target = _package_of_module(name)
                if target and target != source:
                    found.setdefault((source, target), set()).add(where)
    return found


def imported(path: Path) -> set[str]:
    """The absolute module names a file imports; ``from poolhouse.x import y`` counts as ``poolhouse.x`` and ``poolhouse.x.y``."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), str(path))):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert not node.level, f"{path}: a relative import"
            if node.module != "poolhouse":
                found.add(node.module or "")
            found |= {f"{node.module}.{alias.name}" for alias in node.names}
    return found


def _packages() -> set[str]:
    return {_package_of_file(path) for path in ROOT.rglob("*.py") if path != ROOT / "__init__.py"}


def _violations(edges: dict[tuple[str, str], set[str]]) -> set[tuple[str, str]]:
    """Edges that point up a layer, or across one layer in both directions."""
    out: set[tuple[str, str]] = set()
    for source, target in edges:
        if RANK[source] < RANK[target] or (RANK[source] == RANK[target] and (target, source) in edges):
            out.add((source, target))
    return out


def test_the_testfarm_model_imports_only_the_standard_library() -> None:
    files = sorted((ROOT / "testfarm" / "model").glob("*.py"))
    assert files, "poolhouse.testfarm.model holds no module"
    for path in files:
        outside = {name for name in imported(path)
                   if name.split(".")[0] not in sys.stdlib_module_names and not name.startswith("poolhouse.testfarm.model")}
        assert not outside, f"{path.relative_to(REPO)} imports {sorted(outside)}; the model is standard library only"


def test_every_package_is_placed_in_a_layer() -> None:
    unplaced = sorted(_packages() - set(RANK))
    assert not unplaced, f"packages with no layer: {unplaced}"


def test_no_import_reaches_above_its_layer() -> None:
    edges = _imports()
    new = sorted(_violations(edges) - KNOWN)
    detail = [f"{a} -> {b}  {sorted(edges[(a, b)])}" for a, b in new]
    assert not new, "layer violations not in KNOWN:\n" + "\n".join(detail)


def test_known_holds_nothing_already_fixed() -> None:
    stale = sorted(KNOWN - _violations(_imports()))
    assert not stale, f"no longer violations, remove them from KNOWN: {stale}"


def _loaded(module: str, then: str = "pass") -> set[str]:
    """The ``poolhouse`` modules a fresh interpreter loads importing ``module`` and running
    ``then``."""
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(REPO / "src")] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    code = (f"import sys, {module}; {then}; "
            "print('\\n'.join(m for m in sys.modules if m.startswith('poolhouse')))")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          env=env, timeout=120)
    assert done.returncode == 0, done.stderr
    return set(done.stdout.split())


def test_a_client_does_not_load_the_fleet() -> None:
    unwanted = {"poolhouse.fleet.daemon"}
    for module in ("poolhouse.client", "poolhouse.hub", "poolhouse.serve.cli"):
        pulled = _loaded(module) & unwanted
        assert not pulled, f"{module} loads {sorted(pulled)}"


def test_the_beacon_s_memory_number_does_not_load_the_graph(tmp_path: Path) -> None:
    pulled = _loaded(
        "poolhouse.fleet.measuring",
        "poolhouse.fleet.measuring.BenchHost(None, home="
        f"{str(tmp_path)!r}).report()")
    graph = sorted(m for m in pulled if m.startswith("poolhouse.graph"))
    assert not graph, f"the beacon's room number loads {graph}"


def _pyproject() -> dict:
    return tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))


def test_the_wheel_leaves_out_exactly_the_experimental_packages() -> None:
    excluded = _pyproject()["tool"]["hatch"]["build"]["targets"]["wheel"]["exclude"]
    packages = [f"src/poolhouse/{name}" + ("" if (ROOT / name).is_dir() else ".py") for name in EXPERIMENTAL]
    assert all((ROOT / "graph" / f"{name}.py").is_file() for name in GRAPH_EXTRAS)
    assert sorted(excluded) == sorted([*packages, *EXPERIMENTAL_FILES])


def test_the_experimental_files_are_the_ones_the_wheel_leaves_out() -> None:
    for pattern in EXPERIMENTAL_FILES:
        assert list(REPO.glob(pattern)), f"{pattern} matches no file"


def test_no_console_script_runs_an_experimental_package() -> None:
    targets = _pyproject()["project"]["scripts"].values()
    extras = {f"poolhouse.graph.{name}" for name in GRAPH_EXTRAS}
    runs = sorted(t for t in targets if t.split(":")[0].split(".")[1] in EXPERIMENTAL or t.split(":")[0] in extras)
    assert not runs, f"experimental packages run as python -m poolhouse.<name>, not as commands: {runs}"
