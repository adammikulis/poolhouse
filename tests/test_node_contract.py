"""Canonical data shape drift and refusal boundaries."""
from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from generate_node_contract import outputs  # noqa: E402
from node_contract.load import load  # noqa: E402


def public_names() -> set[str]:
    _, rows, _ = load(ROOT / "contracts/node")
    return {row["name"] for row in rows if row["visibility"] == "public"}


def test_private_capabilities_and_observations_are_not_public_types():
    assert not {"SessionLease", "ReceiptId", "ProcessObservation", "AdmittedProducer", "AuditToken"} & public_names()


def test_generated_artifacts_match_canonical_source():
    for path, expected in outputs(ROOT).items():
        assert path.read_text() == expected, str(path.relative_to(ROOT))


@pytest.mark.parametrize("change", ["unknown", "duplicate", "dangling", "private", "authority", "union", "version", "member_collision", "variant_collision", "codec_collision"])
def test_source_refuses_ambiguous_and_authority_bearing_definitions(tmp_path, change):
    source = tmp_path / "node"
    shutil.copytree(ROOT / "contracts/node", source)
    path = source / "types.toml"
    text = path.read_text()
    if change == "unknown":
        text = text.replace('name = "DeviceId"', 'name = "DeviceId"\ntrusted = true')
    elif change == "duplicate":
        text += '\n[[type]]\nname = "DeviceId"\nkind = "scalar"\nvisibility = "public"\nencoding = "hex32"\nissuer = "node"\n'
    elif change == "dangling":
        text = text.replace('type = "Ed25519PublicKey"', 'type = "Absent"')
    elif change == "private":
        text = text.replace('type = "Ed25519PublicKey"', 'type = "SessionLease"')
    elif change == "authority":
        text = text.replace('name = "NodeIdentity"', 'name = "AdmittedProducer"')
    elif change == "union":
        text = text.replace('tag = "kind"', 'tag = "value"')
    elif change == "member_collision":
        text = text.replace('name = "contract_version"', 'name = "to_wire"')
    elif change == "codec_collision":
        text = text.replace('name = "NodeIdentity"', 'name = "ValueError"')
    elif change == "variant_collision":
        text = text.replace('{tag = "none", type = "NoParent"}, {tag = "thread", type = "ParentThread"}',
                            '{tag = "a_b", type = "NoParent"}, {tag = "a__b", type = "ParentThread"}')
    else:
        meta = source / "contract.toml"
        meta.write_text(meta.read_text().replace("version = 1", "version = 2"))
    path.write_text(text)
    with pytest.raises(ValueError):
        load(source)


@pytest.mark.parametrize("change", ["terminal", "duplicate", "atomic", "hold", "borrow", "handle", "error", "shortcut", "initial", "terminals", "checks", "spawn_plan"])
def test_lifecycle_and_adapter_refusals(tmp_path, change):
    source = tmp_path / "node"
    shutil.copytree(ROOT / "contracts/node", source)
    lifecycle = source / "lifecycle.toml"
    adapter = source / "adapters.toml"
    if change == "terminal":
        lifecycle.write_text(lifecycle.read_text().replace('from = "released", event = "consume"', 'from = "consumed", event = "consume"'))
    elif change == "duplicate":
        lifecycle.write_text(lifecycle.read_text().replace('from = "bound", event = "release", to = "released"', 'from = "reserved", event = "bind", to = "released"'))
    elif change == "atomic":
        lifecycle.write_text(lifecycle.read_text().replace('"atomic-single-consumer"', '"unchecked-consumer"'))
    elif change == "hold":
        lifecycle.write_text(lifecycle.read_text().replace('"single-use-hold"', '"reusable-hold"'))
    elif change == "borrow":
        adapter.write_text(adapter.read_text().replace('type = "HeldProcess", ownership = "move"', 'type = "HeldProcess", ownership = "borrow"'))
    elif change == "handle":
        adapter.write_text(adapter.read_text().replace('"AuthenticatedCaller"', '"ProcessObservation"'))
    elif change == "shortcut":
        lifecycle.write_text(lifecycle.read_text().replace('from = "released", event = "consume"', 'from = "reserved", event = "consume"'))
    elif change == "initial":
        lifecycle.write_text(lifecycle.read_text().replace('initial = "reserved"', 'initial = "bound"'))
    elif change == "terminals":
        lifecycle.write_text(lifecycle.read_text().replace('terminal = ["consumed", "cancelled", "invalidated"]', 'terminal = ["consumed", "cancelled"]'))
    elif change == "checks":
        lifecycle.write_text(lifecycle.read_text().replace('"current-generations", ', ''))
    elif change == "spawn_plan":
        adapter.write_text(adapter.read_text().replace(', {name = "plan", type = "SpawnPlan", ownership = "borrow"}', ''))
    elif change == "error":
        adapter.write_text(adapter.read_text().replace('"Io"', '"Self"'))
    with pytest.raises(ValueError):
        load(source)


@pytest.mark.parametrize("change", ["private", "duplicate", "durable", "authority", "unknown"])
def test_operation_source_refuses_missing_types_and_unsafe_shapes(tmp_path, change):
    source = tmp_path / "node"
    shutil.copytree(ROOT / "contracts/node", source)
    path = source / "operations.toml"
    text = path.read_text()
    if change == "private":
        text = text.replace('response = "JobView"', 'response = "SessionLease"')
    elif change == "duplicate":
        text = text.replace('name = "jobs.cancel"', 'name = "jobs.get"')
    elif change == "durable":
        text = text.replace('retry = "read-current-state"', 'retry = "durable-principal-resource-generation-payload-bound"')
    elif change == "authority":
        text = text.replace('"authenticated-current-principal"', '"caller-claims-person"')
    elif change == "unknown":
        text += '\ntrust_payload = true\n'
    path.write_text(text)
    with pytest.raises(ValueError):
        load(source)


def test_source_refuses_nested_nullable_values(tmp_path):
    source = tmp_path / "node"
    shutil.copytree(ROOT / "contracts/node", source)
    path = source / "types.toml"
    path.write_text(path.read_text().replace('item = "ExitCode"', 'item = "OptionalUnixMicros"'))
    with pytest.raises(ValueError, match="nonnullable"):
        load(source)


@pytest.mark.parametrize("change", ["list_bound", "list_private", "range_type", "range_order", "range_overflow"])
def test_collection_and_numeric_source_constraints_refuse(tmp_path, change):
    source = tmp_path / "node"
    shutil.copytree(ROOT / "contracts/node", source)
    path = source / "types.toml"
    text = path.read_text()
    if change == "list_bound":
        text = text.replace('max_items = 100', 'max_items = 0')
    elif change == "list_private":
        text = text.replace('item = "JobView"', 'item = "SessionLease"')
    elif change == "range_type":
        text = text.replace('minimum = 1', 'minimum = true')
    elif change == "range_order":
        text = text.replace('maximum = 100', 'maximum = 0')
    elif change == "range_overflow":
        text = text.replace('maximum = 100', 'maximum = 4294967296')
    path.write_text(text)
    with pytest.raises(ValueError):
        load(source)


@pytest.mark.parametrize("change", ["project_generation", "job_generation", "execution_generation", "job_request"])
def test_agent_operation_source_requires_generation_bindings(tmp_path, change):
    source = tmp_path / "node"
    shutil.copytree(ROOT / "contracts/node", source)
    path = source / "types.toml"
    text = path.read_text()
    if change in {"project_generation", "job_generation", "execution_generation"}:
        text = text.replace('{name = "' + change + '", type = "ResourceGeneration"}',
                            '{name = "' + change + '", type = "ProjectId"}')
        path.write_text(text)
    else:
        path = source / "operations.toml"
        path.write_text(path.read_text().replace('request = "AgentJobStopRequest"', 'request = "AgentJobStartRequest"'))
    with pytest.raises(ValueError, match="generation binding"):
        load(source)


def test_agent_operation_source_refuses_missing_control_revision(tmp_path):
    source = tmp_path / "node"
    shutil.copytree(ROOT / "contracts/node", source)
    path = source / "types.toml"
    path.write_text(path.read_text().replace(', {name = "expected_control_revision", type = "U64"}', ''))
    with pytest.raises(ValueError, match="generation binding"):
        load(source)


@pytest.mark.parametrize("change", ["unit_type", "unit_range", "public_token"])
def test_source_refuses_ambiguous_native_representations(tmp_path, change):
    source = tmp_path / "node"
    shutil.copytree(ROOT / "contracts/node", source)
    path = source / "types.toml"
    text = path.read_text()
    if change == "unit_type":
        text = text.replace('unit = "unix-microseconds"', 'unit = "unix-seconds"')
    elif change == "unit_range":
        text = text.replace('unit = "unix-microseconds"', 'unit = "unix-microseconds"\nminimum = 0\nmaximum = 100')
    else:
        text = text.replace('name = "AuditToken"\nkind = "scalar"\nencoding = "audit-token-le32"\nissuer = "kernel-adapter"\nvisibility = "private"',
                            'name = "AuditToken"\nkind = "scalar"\nencoding = "audit-token-le32"\nissuer = "kernel-adapter"\nvisibility = "public"')
    path.write_text(text)
    with pytest.raises(ValueError):
        load(source)


def test_retained_operation_mapping_matches_current_declarations():
    import json
    import tomllib
    mapping = json.loads((ROOT / "contracts/node/operation-mapping.json").read_text())
    meta, _, _ = load(ROOT / "contracts/node")
    root_names = {row["name"] for row in tomllib.loads((ROOT / "contracts/node/operations.toml").read_text())["operation"]}
    declared = {row["name"]: row for row in meta["operations"] if row["name"] in root_names}
    mapped = {row["operation"]: row for row in mapping["operations"]}
    assert len(mapped) == len(mapping["operations"])
    assert set(mapped) == set(declared)
    for name, operation in declared.items():
        row = mapped[name]
        for source, target in (("request", "request_type"), ("response", "result_type"), ("error", "error_type"),
                               ("subscription", "canonical_subscription"), ("cancellation", "canonical_request_cancellation")):
            assert row[target] == operation[source], name
        references = [row["contract_declaration"], *row["legacy_handlers"], *row["retained_callers"],
                      *(item["site"] for item in row.get("related_unmapped", []))]
        assert all(reference in mapping["sites"] for reference in references), name
    output = mapped["jobs.output.read"]
    assert "member_metrics" not in output["retained_callers"]
    assert "member_metrics" in {item["site"] for item in output["related_unmapped"]}


def domain_fixture(tmp_path):
    """A copy of the real contract: the native service declarations need the real domains' types, so a test adds its fragment beside them."""
    source = tmp_path / "node"
    shutil.copytree(ROOT / "contracts/node", source)
    return source


def domain_value():
    return ('version = 1\nstatus = "proposal"\noperation = []\n'
            '[[type]]\nname = "DomainValue"\nkind = "scalar"\nvisibility = "public"\nencoding = "hex32"\nissuer = "data"\n')


def test_domain_fragments_merge_before_global_type_validation(tmp_path):
    source = domain_fixture(tmp_path)
    (source / "domains" / "z_value.toml").write_text(domain_value())
    (source / "domains" / "a_envelope.toml").write_text(
        'version = 1\nstatus = "proposal"\noperation = []\n'
        '[[type]]\nname = "DomainEnvelope"\nkind = "record"\nvisibility = "public"\n'
        'fields = [{name = "value", type = "DomainValue"}]\n')
    meta, rows, first = load(source)
    files = [row["file"] for row in meta["domains"]]
    assert files == sorted(files) and {"a_envelope.toml", "z_value.toml"} <= set(files)
    assert files.index("a_envelope.toml") < files.index("z_value.toml")
    assert [row["name"] for row in rows].index("DomainValue") < [row["name"] for row in rows].index("DomainEnvelope")
    assert load(source)[2] == first
    value = source / "domains" / "z_value.toml"
    value.write_text(value.read_text().replace('encoding = "hex32"', 'encoding = "uuid"'))
    assert load(source)[2] != first


@pytest.mark.parametrize("change", ["unknown", "empty", "missing_array", "version", "duplicate", "private", "cycle", "duplicate_operation", "unknown_entry"])
def test_domain_fragments_refuse_ambiguous_and_escaping_data(tmp_path, change):
    source = domain_fixture(tmp_path)
    path = source / "domains" / "sample.toml"
    text = domain_value()
    if change == "unknown":
        text = 'unexpected = true\n' + text
    elif change == "empty":
        text = 'version = 1\nstatus = "proposal"\noperation = []\ntype = []\n'
    elif change == "missing_array":
        text = text.replace('operation = []\n', '')
    elif change == "version":
        text = text.replace('version = 1', 'version = true')
    elif change == "duplicate":
        text = text.replace('name = "DomainValue"', 'name = "DeviceId"')
    elif change in {"private", "cycle"}:
        item = "SessionLease" if change == "private" else "DomainValue"
        text = ('version = 1\nstatus = "proposal"\noperation = []\n'
                '[[type]]\nname = "DomainValue"\nkind = "record"\nvisibility = "public"\n'
                'fields = [{name = "value", type = "' + item + '"}]\n')
    elif change == "duplicate_operation":
        text = (source / "operations.toml").read_text().replace('authorization = "node-checked-code"\n', '')
        text = text.replace('[[operation]]', 'type = []\n[[operation]]', 1)
    elif change == "unknown_entry":
        (source / "domains" / "nested").mkdir()
    path.write_text(text)
    with pytest.raises(ValueError):
        load(source)


@pytest.mark.parametrize("target", ["directory", "entry"])
def test_domain_fragments_reject_symlink_metadata_before_reading(tmp_path, monkeypatch, target):
    source = domain_fixture(tmp_path)
    entry = source / "domains" / "sample.toml"
    entry.write_text(domain_value())
    selected = source / "domains" if target == "directory" else entry
    original = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda path: path == selected or original(path))
    with pytest.raises(ValueError):
        load(source)


@pytest.mark.parametrize("change", ["minimum_bool", "minimum_negative", "minimum_over_max", "unique_nonbool"])
def test_collection_bounds_refuse_ambiguous_definitions(tmp_path, change):
    source = domain_fixture(tmp_path)
    constraints = {"minimum_bool": "min_items = true", "minimum_negative": "min_items = -1",
                   "minimum_over_max": "min_items = 3", "unique_nonbool": "unique = 1"}
    (source / "domains" / "collection.toml").write_text(
        'version = 1\nstatus = "proposal"\noperation = []\n'
        '[[type]]\nname = "DomainChoices"\nkind = "list"\nvisibility = "public"\n'
        'item = "DeviceId"\nmax_items = 2\n' + constraints[change] + '\n')
    with pytest.raises(ValueError):
        load(source)


def test_every_contract_domain_has_pinned_operation_evidence():
    import json
    import tomllib
    meta, _, _ = load(ROOT / "contracts/node")
    for domain in meta.get("domains", []):
        name = Path(domain["file"]).stem
        source = tomllib.loads((ROOT / "contracts/node/domains" / domain["file"]).read_text())
        evidence = json.loads((ROOT / "contracts/node/domain-evidence" / (name + ".json")).read_text())
        mappings = evidence.get("operation_mapping", evidence.get("operations"))
        actual = [row.get("operation", row.get("name")) for row in mappings]
        assert len(set(actual)) == len(actual), name
        declared = {row["name"]: row for row in source["operation"]}
        assert set(actual) == set(declared), name
        assert len(evidence["source_commit"]) == 40
        for row in mappings:
            operation = declared[row.get("operation", row.get("name"))]
            for field in ("request", "response", "authorization"):
                if field in row:
                    assert row[field] == operation[field], (name, operation["name"], field)


def test_approval_contract_keeps_effect_holds_without_suppressing_requests():
    import tomllib

    domain = tomllib.loads((ROOT / "contracts/node/domains/approvals.toml").read_text())
    types = {item["name"]: item for item in domain["type"]}
    states = {item["tag"] for item in types["ApprovalState"]["variants"]}
    errors = {item["tag"] for item in types["ApprovalError"]["variants"]}
    assert "hold_running" in states and "held" not in states
    assert not {"held", "backoff"} & errors
    assert "ApprovalDelivery" not in types
    assert "delivery" not in {field["name"] for field in types["ApprovalView"]["fields"]}
    cancel = next(op for op in domain["operation"] if op["name"].endswith("cancel"))
    assert not any("fatigue" in rule for rule in cancel["authorization"])
    assert all("fatigue" not in path.read_text().lower() for path in (ROOT / "contracts/node/domains").glob("*.toml"))


@pytest.mark.parametrize("check", [True, False])
@pytest.mark.parametrize("kind", ["stale", "file_symlink", "directory_symlink", "ancestor_symlink"])
def test_generator_refuses_unsafe_rust_output_paths(tmp_path, monkeypatch, capsys, check, kind):
    import generate_node_contract as generator

    shutil.copytree(ROOT / "contracts/node", tmp_path / "contracts/node")
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel.rs"
    sentinel.write_text("original\n")
    rust = tmp_path / "app/poolhouse-node/src/contract_types"
    if kind == "ancestor_symlink":
        (tmp_path / "app").symlink_to(outside, target_is_directory=True)
    else:
        rust.parent.mkdir(parents=True)
        if kind == "directory_symlink":
            rust.symlink_to(outside, target_is_directory=True)
        else:
            rust.mkdir()
            if kind == "file_symlink":
                (rust / "core.rs").symlink_to(sentinel)
            else:
                (rust / "obsolete.rs").write_text("unowned\n")
    monkeypatch.setattr(generator, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["generate_node_contract.py", *(["--check"] if check else [])])
    with pytest.raises(SystemExit, match="1"):
        generator.main()
    assert "generated" in capsys.readouterr().err
    assert sentinel.read_text() == "original\n"
    assert not (tmp_path / "app/poolhouse-node/src/contract_operations.rs").exists()
    assert list(outside.iterdir()) == [sentinel]
    if kind == "stale":
        assert (rust / "obsolete.rs").read_text() == "unowned\n"


def test_generator_refuses_aliasing_rust_module_sources(tmp_path):
    import generate_node_contract as generator

    domain_fixture(tmp_path / "contracts")
    for filename, name in [("a-b.toml", "LayoutFirst"), ("a_b.toml", "LayoutSecond")]:
        (tmp_path / "contracts/node/domains" / filename).write_text(domain_value().replace("DomainValue", name))
    with pytest.raises(ValueError, match="ambiguous canonical Rust module"):
        generator.outputs(tmp_path)


@pytest.mark.parametrize("method, change", [
    ("authenticate_producer", "launch"),
    ("receive_producer_message", "borrow"),
    ("hold_spawn", "binding"),
    ("hold_spawn", "plan"),
    ("inspect_caller", "running"),
    ("inspect_caller", "binding"),
    ("cleanup_before_consume", "obligation"),
    ("cancel_hold", "revoked"),
    ("terminate", "obligation"),
    ("release", "flat_failure"),
    ("hold_spawn", "flat_failure"),
    ("terminate", "unit_result"),
    ("cancel_hold", "wrong_phase"),
    ("receive_producer_message", "duplicate"),
    ("inspect_caller", "unknown"),
    ("release", "unknown_failure"),
])
def test_native_adapter_refuses_lost_provenance_or_custody(tmp_path, method, change):
    source = tmp_path / "node"
    shutil.copytree(ROOT / "contracts/node", source)
    path = source / "adapters.toml"
    text = path.read_text()
    chunks = text.split("[[method]]")
    index = next(i for i, chunk in enumerate(chunks) if f'name = "{method}"' in chunk)
    chunk = chunks[index]
    if change in {"launch", "binding", "plan", "running", "obligation", "revoked"}:
        chunk, count = re.subn(r',? ?\{name = "' + change + r'", type = "[A-Za-z]+", ownership = "[a-z]+"\}', "", chunk)
        assert count == 1
    elif change == "borrow":
        chunk = chunk.replace('ownership = "borrow"', 'ownership = "move"')
    elif change == "flat_failure":
        chunk = chunk[:chunk.index("failure =")] + 'failure = "NativeAdapterError"\n'
    elif change == "unknown_failure":
        chunk = chunk.replace('failure = "OwnedReleaseFailure"', 'failure = "MissingFailure"')
    elif change == "unit_result":
        chunk = chunk.replace('result = "HolderCleanup"', 'result = "unit"')
    elif change == "wrong_phase":
        chunk = chunk.replace('type = "TerminalCleanupObligation"', 'type = "BeforeConsumeObligation"')
    elif change == "duplicate":
        chunk += "\n[[method]]" + chunk
    elif change == "unknown":
        chunk = chunk.replace(f'name = "{method}"', 'name = "inspect_unbound"')
    assert chunk != chunks[index]
    chunks[index] = chunk
    path.write_text("[[method]]".join(chunks))
    with pytest.raises(ValueError):
        load(source)


def test_native_adapter_declarations_remain_private_and_without_proof_issuers():
    from node_contract import adapters
    source = adapters.render(adapters.load(ROOT / "contracts/node"))
    assert "pub(crate) trait NativeCallerPlatform<G: NativeGraph>" in source
    assert ": native_seal::Platform" in source
    assert "pub trait NativeCallerPlatform" not in source
    assert "pub(crate) trait NativeGraph: NativeInstallationGraph + native_seal::Graph + Sized" in source
    assert "pub(crate) trait NativeInstallationGraph: native_seal::InstallationGraph + Sized" in source
    assert "type Binding: BindingProjection<Self>;" in source
    assert not {"VerifiedProducerLaunch", "AuthenticatedProducerMessage", "HolderCleanup", "OwnedCleanupFailure"} & public_names()
    assert "impl NativeCallerPlatform" not in source


@pytest.mark.parametrize("requirement", [
    "version", "authenticated-native-birth-or-same-producer-resume",
    "authenticated-native-invocation", "stable-original-occurrence-identity",
    "producer-stream-global-event-deduplication", "current-producer-boot-and-admission",
    "one-effect-permit-pending-on-loss-or-crash-no-replacement",
    "atomically-revoke-authorization-before-returning-physical-cleanup-obligations",
])
def test_lifecycle_v2_refuses_weakened_event_or_cleanup_semantics(tmp_path, requirement):
    source = tmp_path / "node"
    shutil.copytree(ROOT / "contracts/node", source)
    path = source / "lifecycle.toml"
    text = path.read_text()
    if requirement == "version":
        text = text.replace("version = 2", "version = 1")
    else:
        text = text.replace('"' + requirement + '"', '"unchecked-replacement"', 1)
    assert text != path.read_text()
    path.write_text(text)
    with pytest.raises(ValueError):
        load(source)

