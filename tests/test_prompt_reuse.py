"""A long coding session keeps the model server's prompt cache: a request that rewrites history the server had read is seen and said, an agent's
status says how far the server is in reading, the server's prompt cache holds more than one conversation, and nothing a stop does loses what the
run had spent.

PLUMBING ONLY: no model is served and no harness runs. The bridge, the HTTP between it and the server, the record and the state folder are real; the
server is the suite's canned one, which says it is not a model, and the requests are written here.
"""
from __future__ import annotations

import contextlib
import json
import os
import time
from types import SimpleNamespace

import pytest

from poolhouse import (
    agent_task_notices,
    agent_task_passes,
    agent_task_record,
    agent_task_recorder,
    agent_task_resume,
    agent_task_review,
    agent_task_store as store,
    agent_task_stream,
    harnessing,
    http,
    leasetable,
    ownership,
)
from poolhouse.isolation import Lease, ModelBridge, model_bridge, prompt_watch
from poolhouse.serve import LlamaServerBackend, ServerManager, admission, ledger, node_memory
from poolhouse.serve.backend import ServerSpec
from poolhouse.serve.broker import Ask, Broker
from poolhouse.serve.events import Caller
from poolhouse.serve.ports import free_port
from poolhouse.serve.process import kill_process_tree
from poolhouse.serve.serving import Serving
from poolhouse.testing import canned
from tests.model_pins import pinned

pytest_plugins = ["serve_node"]

CHAT = "/v1/chat/completions"
LONG = "PLUMBING " * 8_000
"""A text of 72,000 characters, far past what is worth saying when it has to be read again."""
SUMMARIZE = "You MUST summarize the conversation above into a structured summary that will be given to another agent to resume the work."
WORK = agent_task_review.Pass("work", 0, "task", "brief", ("shell",), "guarded", None)


def tool(name):
    return {"type": "function", "function": {"name": name, "description": "PLUMBING", "parameters": {"type": "object"}}}


def asked(*messages, tools=("glob", "read")):
    return {"model": canned.CANNED_MODEL_ID, "tools": [tool(each) for each in tools],
            "messages": [{"role": "system", "content": "PLUMBING system"}, *messages]}


def said(role, content):
    return {"role": role, "content": content}


FIRST = (said("user", "PLUMBING task"),)
GROWN = (*FIRST, said("assistant", LONG), said("tool", LONG))


def seen(watch, body, route=CHAT):
    return watch.sent(route, json.dumps(body).encode())


def test_a_conversation_that_only_grows_is_never_reported_and_a_summary_of_all_of_it_is_named_a_compaction():
    watch = prompt_watch.Watch()
    for body in (asked(*FIRST), asked(*GROWN), asked(*GROWN, said("assistant", "more"), said("tool", LONG))):
        got = seen(watch, body)
        assert not got.rewrite and not got.compaction, got
    got = seen(watch, asked(*GROWN, said("assistant", "more"), said("tool", LONG), said("user", SUMMARIZE)))
    assert got.compaction and not got.rewrite, got


def test_a_request_with_another_tool_list_is_said_with_where_it_differs_and_how_much_is_read_again():
    watch = prompt_watch.Watch()
    seen(watch, asked(*GROWN))
    got = seen(watch, asked(*GROWN, said("user", SUMMARIZE), tools=("glob", "opencode_worktree_create", "read")))
    assert got.compaction and "tool 2 (opencode_worktree_create where read was)" in got.rewrite, got
    assert "PLUMBING system" not in got.rewrite and "PLUMBING PLUMBING" not in got.rewrite, "it names places, never text"
    assert not seen(watch, asked(*GROWN, said("assistant", "next"))).rewrite, "the conversation it came from goes on unreported"


def test_a_history_cut_or_edited_is_said_and_a_short_request_of_its_own_is_not():
    watch = prompt_watch.Watch()
    seen(watch, asked(*GROWN))
    assert not seen(watch, asked(said("user", "PLUMBING: name this conversation"), tools=())).rewrite, "a title costs next to nothing to read"
    pruned = (*FIRST, said("assistant", LONG), said("tool", "[cleared]"), said("assistant", LONG))
    got = seen(watch, asked(*pruned))
    assert "message 4 (tool)" in got.rewrite, got


def test_what_a_hosted_style_harness_moves_between_requests_without_changing_the_prompt_is_not_a_rewrite():
    watch = prompt_watch.Watch()

    def messages(cch, *said_):
        return {"system": [{"type": "text", "text": f"x-anthropic-billing-header: cc_version=2.1; cch={cch};PLUMBING"}], "messages": list(said_)}

    marked = {"type": "text", "text": LONG, "cache_control": {"type": "ephemeral"}}
    seen(watch, messages("a5145", {"role": "user", "content": [marked]}), "/v1/messages")
    got = seen(watch, messages("0b9f2", {"role": "user", "content": LONG}, {"role": "assistant", "content": "next"}), "/v1/messages")
    assert not got.rewrite, got


def test_the_summary_of_a_compaction_replaces_the_history_without_being_called_a_rewrite():
    watch = prompt_watch.Watch()
    seen(watch, asked(*GROWN))
    assert seen(watch, asked(*GROWN, said("user", SUMMARIZE))).compaction
    checkpoint = said("user", f"<conversation-checkpoint>\n{LONG}\n</conversation-checkpoint>")
    for body in (asked(checkpoint), asked(checkpoint, said("assistant", LONG), said("tool", "PLUMBING"))):
        got = seen(watch, body)
        assert not got.rewrite, got
    other = seen(watch, asked(checkpoint, said("assistant", LONG), tools=("opencode_x",)))
    assert "tool 1" in other.rewrite, "after it, a change is said as before"


OURS = ("PLUMBING our newest tool result, long enough to be ours",)


def slot(prompt=OURS[0], **counts):
    return {"is_processing": True, "prompt": f"<templated>{prompt}</templated>", "n_prompt_tokens": 900, "n_prompt_tokens_cache": 0,
            "next_token": [{"n_decoded": 0}], **counts}


@pytest.mark.parametrize("slots,found", [
    ([slot(n_prompt_tokens=40_960, n_prompt_tokens_cache=8)], (40_960, 8, 0)),
    ([slot(next_token={"n_decoded": 12})], (900, 0, 12)),
    ([slot("another client's"), slot(n_prompt_tokens=7)], (7, 0, 0)),
    ([slot("another client's")], None),
    ([{"is_processing": True, "n_prompt_tokens": 900}], None),
    ([slot(is_processing=False)], None),
    ([slot(n_prompt_tokens=0)], None),
    ({"error": "PLUMBING"}, None),
])
def test_progress_is_read_from_the_counters_of_the_slot_that_holds_this_sessions_request(slots, found):
    got = prompt_watch.progress(slots, OURS)
    assert (None if got is None else (got.read, got.cached, got.written)) == found
    assert prompt_watch.progress(slots, ()) is None, "a request that cannot be told from another's is given no counts"


def until(holds, seconds=10.0):
    over = time.monotonic() + seconds
    while not (found := holds()) and time.monotonic() < over:
        time.sleep(0.02)
    return found


def test_the_bridge_says_what_it_saw_and_how_far_the_server_is_while_a_request_is_with_it():
    with canned.canned_server() as server:
        server.api_key = "PLUMBING-key"
        server.slots = [{"id": 0, "is_processing": True, "n_prompt_tokens": 4096, "n_prompt_tokens_cache": 0, "next_token": [{"n_decoded": 0}],
                         "prompt": f"PLUMBING prompt text the bridge must not keep: PLUMBING task {LONG} {SUMMARIZE}"}]
        looks = []

        def slow(_body):
            looks.append(until(lambda: (look := bridge.look()).progress and look))
            return "PLUMBING"

        bridge = ModelBridge(server.base_url, Lease.of(canned.CANNED_MODEL_ID, 262_144, 1), key=server.api_key)
        try:
            url = f"http://127.0.0.1:{bridge.start()}{CHAT}"
            options = http.Options(headers={"Authorization": f"Bearer {bridge.token}"}, timeout=30)
            http.request_json(url, payload=asked(*GROWN), options=options)
            server.canned = canned.Canned(answer=slow)
            http.request_json(url, payload=asked(*GROWN, said("user", SUMMARIZE), tools=("opencode_x",)), options=options)
            [during] = looks
            after = until(lambda: (look := bridge.look()) and not look.compacting and look)   # the answer arrives before the bridge is done
        finally:
            bridge.stop()
        assert during.compacting and during.progress.read == 4096 and not during.waiting, during
        assert "opencode_x" in during.rewrites[0] and after.rewrites == during.rewrites and not after.compacting and after.progress is None, after
        assert "PLUMBING prompt text" not in repr(during)


@contextlib.contextmanager
def bridged(server, watch=None):
    """A bridge on the canned ``server``, comparing with ``watch`` where one is given, and ``ask(body)`` through it."""
    bridge = ModelBridge(server.base_url, Lease.of(canned.CANNED_MODEL_ID, 262_144, 1), key=server.api_key)
    if watch is not None:
        bridge.watch = watch
    try:
        url = f"http://127.0.0.1:{bridge.start()}{CHAT}"
        options = http.Options(headers={"Authorization": f"Bearer {bridge.token}"}, timeout=30)
        yield SimpleNamespace(bridge=bridge, ask=lambda body: http.request_json(url, payload=body, options=options))
    finally:
        bridge.stop()


def test_the_switches_of_the_chat_template_reach_the_server_and_nothing_else_under_their_name():
    """An agent turns thinking off by them; without them a Qwen template thinks at its highest effort."""
    with canned.canned_server() as server, bridged(server) as through:
        wanted = {"enable_thinking": False, "preserve_thinking": True, "reasoning_effort": "low"}
        through.ask({**asked(*FIRST), "chat_template_kwargs": {**wanted, "custom": "PLUMBING", "bos_token": "x"}})
        through.ask({**asked(*FIRST), "chat_template_kwargs": {"enable_thinking": "no", "reasoning_effort": "PLUMBING"}})
        through.ask({**asked(*FIRST), "chat_template_kwargs": "PLUMBING"})
        first, wrong, text = server.bodies
    assert first["chat_template_kwargs"] == wanted
    assert "chat_template_kwargs" not in wrong and "chat_template_kwargs" not in text


def test_a_rewrite_between_two_boxes_of_one_conversation_is_seen():
    watch = prompt_watch.Watch()
    with canned.canned_server() as server:
        with bridged(server, watch=watch) as first:
            first.ask(asked(*GROWN))
        with bridged(server, watch=watch) as second:
            second.ask(asked(*GROWN, tools=("glob", "opencode_x")))
            got = second.bridge.look().rewrites
    assert len(got) == 1 and "opencode_x" in got[0], got


def test_the_servers_counters_are_asked_for_at_intervals_without_following_a_redirect(monkeypatch):
    calls, real = [], http.request_json

    def counted(url, **more):
        if url.endswith("/slots"):
            calls.append(more["options"])
        return real(url, **more)

    monkeypatch.setattr(model_bridge.http, "request_json", counted)
    with canned.canned_server() as server:
        server.slots = [slot("another client's"), slot("another client's")]

        def slow(_body):
            for _ in range(40):
                through.bridge.look()
                time.sleep(0.02)
            return "PLUMBING"

        server.canned = canned.Canned(answer=slow)
        with bridged(server) as through:
            through.ask(asked(*FIRST))
    assert len(calls) == 1 and calls[0].follow_redirects is False, calls


def a_run(name="reuse-1"):
    store.save(store.AgentTask(name, "lead-1", "board", "task", "/tmp/work", "Plumbing-Q4.gguf", edit=True, permissions="guarded"))
    store.set_status(name, "working", "alias")
    return name


def look(read=0, cached=0, written=0, **known):
    """What a bridge knows: the server's counts, and ``waiting``, ``compacting`` or ``rewrites`` where a test names them."""
    progress = None if known.get("waiting") else prompt_watch.Progress(read, cached, written)
    return prompt_watch.Look(progress=progress, **known)


def finished(going, input_tokens, cache_read, output):
    stream = agent_task_stream.Stream(record=going)
    stream.line(b'{"type": "step_start", "part": {}}')
    used = {"input": input_tokens, "output": output, "cache": {"read": cache_read}}
    stream.line(json.dumps({"type": "step_finish", "part": {"reason": "tool-calls", "tokens": used}}).encode())


def doing(name):
    return agent_task_record.doing("working", store.status(name), time.time())


def test_the_status_says_how_much_of_the_prompt_is_read_when_it_is_generating_and_when_it_compacts():
    name = a_run()
    going = agent_task_recorder.of(name).of_pass(WORK)
    finished(going, 600, 164_000, 2_000)
    going.beat(True, look(40_960, 8))
    assert "reading its prompt: 40,960 of about 166,600 tokens (24%)" in doing(name), doing(name)
    going.beat(True, look(166_600, 164_000, 1_234))
    assert "generating: 1,234 tokens written" in doing(name), doing(name)
    going.beat(True, look(waiting=True))
    assert "waiting for the model server's slot" in doing(name), doing(name)
    going.beat(True, look(8_192, compacting=True, compactions=1))
    going.beat(True, look(8_200, compacting=True, compactions=1))
    assert "compacting the conversation, reading its prompt: 8,200 of about 166,600" in doing(name), doing(name)
    [event] = [each for each in agent_task_record.read(name)[0] if each["kind"] == "compaction"]
    assert event["turn"] == 1
    going.beat(True, look(9_000, compactions=1))   # the first request after it: the history it replaced says nothing of its size
    assert "reading its prompt: 9,000 tokens so far" in doing(name), doing(name)
    finished(going, 40_000, 5_000, 100)
    assert not [each for each in agent_task_record.read(name)[0] if each["kind"] == "reread"], "the shorter history is read once, as it must be"
    going.beat(False)
    assert store.status(name)["now"]["doing"] == "idle" and "reading" not in doing(name)


def test_a_continued_pass_is_held_to_the_conversation_it_took_up_and_a_review_starts_its_own():
    name = a_run("reuse-4")
    recorder = agent_task_recorder.of(name)
    finished(recorder.of_pass(WORK), 100_000, 0, 100)
    finished(recorder.of_pass(agent_task_review.Pass("review", 1, "task", "brief", ("read",), "read-only", None)), 40_000, 0, 100)
    assert not [each for each in agent_task_record.read(name)[0] if each["kind"] == "reread"]
    again = agent_task_review.Pass("work", 0, "task", "brief", ("shell",), "guarded", None)
    finished(recorder.of_pass(again), 100_200, 0, 100)   # the server restarted, or another conversation took the slot
    [event] = [each for each in agent_task_record.read(name)[0] if each["kind"] == "reread"]
    assert event["input_tokens"] == 100_200


def test_the_lead_is_told_of_the_first_rewrite_and_the_first_reread_of_a_run_and_the_record_holds_the_rest():
    name = a_run("reuse-5")
    told = []
    teller = agent_task_notices.Teller(name, lambda about, text: told.append(about))
    going = agent_task_recorder.of(name).of_pass(WORK)
    finished(going, 100_000, 0, 100)
    for number in range(4):
        going.beat(True, look(10, rewrites=[f"PLUMBING: differs at message {number}"]))
        finished(going, 160_000 + number, 0, 100)
    teller.look()
    kinds = [each["kind"] for each in agent_task_record.read(name)[0]]
    assert (kinds.count("rewrite"), kinds.count("reread")) == (4, 4), kinds
    assert sorted(told) == ["history rewritten", "prompt read again"], told


def test_a_rewritten_history_and_a_history_read_again_are_recorded_and_told_to_the_lead():
    name = a_run("reuse-2")
    told = []
    teller = agent_task_notices.Teller(name, lambda about, text: told.append((about, text)))
    going = agent_task_recorder.of(name).of_pass(WORK)
    finished(going, 30_000, 0, 100)   # the first step reads all of its prompt, as every first one does
    finished(going, 200, 30_000, 100)
    finished(going, 40_000, 30_300, 100)   # a long new tool result is read once, with everything before it still reused
    finished(going, 100, 70_400, 100)
    going.beat(True, look(10, rewrites=["PLUMBING: differs at tool 2"]))
    going.beat(True, look(20, rewrites=["PLUMBING: differs at tool 2"]))
    finished(going, 160_000, 4_000, 100)
    teller.look()
    kinds = [each["kind"] for each in agent_task_record.read(name)[0]]
    assert kinds.count("rewrite") == 1 and kinds.count("reread") == 1, kinds
    assert [about for about, _ in told] == ["history rewritten", "prompt read again"], told
    assert "differs at tool 2" in told[0][1] and "160,000" in told[1][1], told


def test_a_lease_that_cannot_be_given_up_leaves_the_stop_that_was_on_its_way(monkeypatch):
    """A runtime upgrade replaces the broker while a run is being stopped: giving the lease up then fails, and the run still ends as stopped."""

    @contextlib.contextmanager
    def leased():
        try:
            yield "http://127.0.0.1:1", SimpleNamespace(serving=SimpleNamespace(slot_context=32_768)), "m.gguf"
        finally:
            raise RuntimeError("PLUMBING: no broker is running on this machine")

    monkeypatch.setattr(agent_task_resume.claude, "alias_of", lambda *_: canned.CANNED_MODEL_ID)
    with pytest.raises(SystemExit) as stopped, agent_task_resume.Model(leased, lambda _model: None):
        raise SystemExit(143)
    assert stopped.value.code == 143
    with agent_task_resume.Model(leased, lambda _model: None):
        pass


KV = 26_000 * 262_144
"""The bytes of KV cache of a window of 262,144 tokens at 26,000 bytes a token: about 6.5 GiB."""


@pytest.mark.parametrize("total_gib,left_gib,kv,expected", [
    (128, 100, KV, 4 * KV // 2**20),   # two conversations
    (128, 30, KV, 22 * 1024),          # what the model leaves, less a sixteenth of the machine for later servers
    (64, 60, KV, 16 * 1024),           # a quarter of the machine
    (128, 16, KV, None),               # llama-server's own 8192 MiB holds as much
    (128, -5, KV, None),
    (32, 20, KV, None),
    (128, 100, 0, None),
])
def test_the_prompt_cache_of_a_coding_session_holds_two_conversations_only_in_memory_the_model_leaves(total_gib, left_gib, kv, expected):
    assert harnessing.prompt_cache_mb(kv, total_gib * 2**30, left_gib * 2**30) == expected


def test_a_prompt_cache_asked_for_is_counted_in_what_the_server_takes(monkeypatch, tmp_path):
    monkeypatch.setattr(admission, "_size", lambda ref: 10**9 if ref else 0)
    spec = ServerSpec(model=str(tmp_path / "PLUMBING.gguf"), context=4096)
    asked_for = ServerSpec(model=spec.model, context=4096, cache_ram_mb=20_000)
    assert admission.estimate_bytes(asked_for) - admission.estimate_bytes(spec) == 20_000 * 2**20


@pytest.fixture
def sizing(monkeypatch, tmp_path, serve_leases):
    """A 128 GiB machine that admits 90 GiB, a window of `KV` bytes and a build that takes ``--cache-ram``. Call it with the GiB the
    model's server takes without a prompt cache."""
    monkeypatch.setenv("LLAMA_CPP_SERVER", str(canned.canned_binary(tmp_path)))
    monkeypatch.setattr(harnessing.profile, "profile_for", lambda *_a, **_k: None)
    monkeypatch.setattr(harnessing, "drafted", lambda config, *_a, **_k: config)
    monkeypatch.setattr(harnessing.estimate, "read_meta", lambda _path: {"PLUMBING": 1})
    monkeypatch.setattr(harnessing.estimate, "estimate_meta", lambda *_a, **_k: SimpleNamespace(kv_cache_bytes=KV))
    monkeypatch.setattr(harnessing.hub, "total_memory", lambda: 128 * 2**30)
    monkeypatch.setattr(harnessing.admission, "budget_mb", lambda: 90 * 1024)

    def takes(need_gib):
        monkeypatch.setattr(harnessing.admission, "estimate_bytes",
                            lambda spec: need_gib * 2**30 + (spec.cache_ram_mb or 0) * 2**20)
        return harnessing.config_for("/PLUMBING/m.gguf", harnessing.Want(ctx=262_144), lambda _line: None)

    return takes


def test_a_coding_session_asks_for_that_prompt_cache_when_it_starts_the_server(sizing):
    got = sizing(55)   # leaves 35 GiB: room for both conversations of `KV` bytes, twice each
    assert got.serving.cache_ram_mb == 4 * KV // 2**20 == got.lease()["cache_ram_mb"]


@pytest.mark.parametrize("flags,env", [(("--cache-ram", "4096"), None), (("-cram", "0"), None), ((), "4096")])
def test_a_prompt_cache_the_person_set_is_left_as_set(sizing, monkeypatch, flags, env):
    config = harnessing.Config(serving=harnessing.Serving(model="/PLUMBING/m.gguf", slot_context=262_144, extra_args=flags))
    monkeypatch.setattr(harnessing.profile, "profile_for", lambda *_a, **_k: SimpleNamespace(config=lambda **_k: config))
    monkeypatch.setattr(harnessing.profile, "said", lambda _measured: "PLUMBING")
    if env:
        monkeypatch.setenv("LLAMA_ARG_CACHE_RAM", env)
    assert sizing(40).serving.cache_ram_mb is None


def test_a_delegate_and_its_reviewer_are_told_to_batch_reads_and_run_only_affected_tests():
    for brief in (agent_task_passes.BRIEF, agent_task_review.BRIEF, agent_task_review.FIX):
        said = " ".join(brief.split())
        assert "in one step" in said and "never read again what the conversation already holds" in said
    assert "not shell commands" in " ".join(agent_task_passes.BRIEF.split())
    work = " ".join(agent_task_passes.SHELL_WORK.split())
    assert "`scripts/test quick`" in work and "only to reproduce a failure" in work and "never a whole tier" in work


@pytest.mark.parametrize("need_gib,other_gib,cache_gib", [
    (40, 30, 12),     # the 20 GiB the two servers leave, less the 8 GiB kept for later ones
    (40, 40, None),   # what is left after that is under llama-server's own 8192 MiB
    (55, 20, None),
    (30, 55, None),
    (55, 40, None),   # does not fit with or without a cache
])
def test_the_prompt_cache_is_sized_from_what_the_live_servers_leave(sizing, need_gib, other_gib, cache_gib):
    other = ServerSpec(model="/PLUMBING/other.gguf", port=1)
    ledger.save(ownership.lease_file(), {"1": ledger.entry(other, backend="PLUMBING", lease="", est_mb=other_gib * 1024)})
    got = sizing(need_gib)
    assert got.serving.cache_ram_mb == (cache_gib and cache_gib * 1024)
    records = ownership.recorded_servers()
    with_cache = need_gib * 1024 + (got.serving.cache_ram_mb or 0)
    assert ledger.fits(records, with_cache)[0] == ledger.fits(records, need_gib * 1024)[0]


def test_the_prompt_cache_leaves_the_memory_a_lease_that_is_no_server_holds(sizing, serve_leases):
    serve_leases.budget(90 * 1024)
    assert serve_leases.acquire([leasetable.memory(30 * 1024)], leasetable.Terms(pid=os.getpid()))["state"] == "held"
    assert sizing(40).serving.cache_ram_mb == 12 * 1024


def test_a_build_without_the_prompt_cache_flag_is_asked_for_no_prompt_cache(sizing, monkeypatch, tmp_path):
    older = tmp_path / "older"
    older.mkdir()
    lacking = "\n".join(line for line in canned.LLAMA_SERVER_HELP.splitlines() if "--cache-ram" not in line) + "\n"
    monkeypatch.setenv("LLAMA_CPP_SERVER", str(canned.canned_binary(older, help_text=lacking)))
    got = sizing(40)
    assert got.serving.cache_ram_mb is None and "cache_ram_mb" not in got.lease()


@pytest.mark.parametrize("through", ["start", "lease"])
def test_a_start_beside_a_held_server_is_not_refused_for_its_prompt_cache(monkeypatch, tmp_path, serve_leases, through):
    """PLUMBING servers: the broker and the admission are real; only the sizes are large, said by the budget and the first one's cache."""
    binary = canned.canned_binary(tmp_path)
    monkeypatch.setenv("LLAMA_CPP_SERVER", str(binary))
    monkeypatch.setenv(admission.ENV_WAIT, "2")
    for module in (admission, node_memory):   # the records and the node's table are given the same budget
        monkeypatch.setattr(module, "budget_mb", lambda: 90 * 1024)
    monkeypatch.setattr(harnessing.hub, "total_memory", lambda: 256 * 2**30)
    monkeypatch.setattr(harnessing.estimate, "read_meta", lambda _path: {"PLUMBING": 1})
    monkeypatch.setattr(harnessing.estimate, "estimate_meta", lambda *_a, **_k: SimpleNamespace(kv_cache_bytes=20 * 2**30))
    first, second = (tmp_path / f"{name}-{tmp_path.name}.gguf" for name in ("PLUMBING-first", "PLUMBING-second"))
    for path in (first, second):
        path.write_bytes(b"GGUF" + b"\x00" * 64)
        pinned(path)
    broker = Broker(ServerManager(LlamaServerBackend(binary=binary)), idle_s=3600.0, scan=lambda: [])
    try:
        held = broker.lease(Ask(purpose="first", models=(str(first),), pid=os.getpid(),
                                spec={"context": 512, "cache_ram_mb": 60 * 1024}), timeout=30)
        cache = harnessing.conversation_cache_mb(str(second), Serving(model=str(second), slot_context=512))
        assert cache and cache > 8192
        settings = {"context": 512, "cache_ram_mb": cache}
        if through == "lease":
            port = broker.lease(Ask(purpose="second", models=(str(second),), pid=os.getpid(), spec=settings), timeout=30).port
        else:
            port = broker.start(ServerSpec(model=str(second), port=free_port(), **settings), Caller(pid=os.getpid()), timeout=30).port
        assert {held.port, port} <= set(broker.servers)
    finally:
        for one in list(broker.servers.values()):
            if one.pid and one.ours:
                kill_process_tree(one.pid)
