# Finding and serving a model

## Finding a model

The Hub has models newer than anything written down here, and newer than anything an assistant
was trained on. Look rather than remember:

```
$ poolhouse-models find gemma-4 E4B
    588135  unsloth/gemma-4-E4B-it-qat-GGUF
    563542  unsloth/gemma-4-E4B-it-GGUF
    307153  ggml-org/gemma-4-E4B-it-GGUF
$ poolhouse-models files unsloth/gemma-4-E4B-it-qat-GGUF
    4.1G  hf:unsloth/gemma-4-E4B-it-qat-GGUF/gemma-4-E4B-it-qat-Q4_K_M.gguf
```

Publishers in `PREFER` are ranked first — the Hub's own ordering puts whatever is popular
at the top, which for a model released last week is somebody's remix rather than the
release. The printed reference is what `poolhouse-serve up` takes; Poolhouse fetches it into the
Hub cache on first use through the same pull as `poolhouse-models fetch` (llama-server is handed the
file, never a reference), so there is no separate fetching step. A repository whose publisher is
not in `PREFER`, or whose name says the model was altered, waits for a person's approval first
(`docs/model-discovery.md`, "Publisher trust").

## Serving a model

Managed serving uses `q8_0` for both K and V caches, including the prediction head, on
every backend that can: `ServerSpec`, `Serving`, `poolhouse-serve up`, measured profiles
(one that pins `f16` keeps it; one that names nothing gets `q8_0`) and the memory admission
(`poolhouse.kvtype.DEFAULT_KV_CACHE` is the one place the default lives).
`--kv f16` and `--draft-kv f16` select full precision explicitly, `--kv q4_0` opts into
the smaller cache, and `--kv K/V` sets the halves apart. These settings do not change the
model weights' quantization. `up` and `status` print the types a server really has.

Why `q8_0`: it stores 34 bytes per 32 values, about half of f16, at near-f16 quality
(measured 2026-09-02 on Flash-Next: F1 unchanged, faster). K is more sensitive to
quantisation than V, so `q4_0` is an opt-in for people who need the memory; `f16` is for
people who need full precision. A quantised V cache needs flash attention, which `up` turns on;
where flash attention is off or a model's head size has no kernel for it, V stays `f16` (K
stays quantised) and `up` prints one line saying so. A draft head's own cache follows the
same default and the same fallback. A recurrent layer's state (DeltaNet, Mamba) is not a KV
cache and is never quantised. An embedding or reranking server keeps no chat cache and gets
no flag.

MLX weights (`mlx:` models, tree-verified decoding) store the attention caches in 8 bits
(group size 64) by default: `--kv q8_0` is 8 bits, `q4_0` is 4, `f16` keeps them unquantised.
MLX has one width for K and V together, so a pair that differs uses the higher of the two and
`up` says so. Only plain attention layers quantise; a hybrid model's recurrent layers keep
their state, and the server's log says how many of its layers did. A layout whose attention has
no quantised path, or heads narrower than 64 values, stays f16 with the reason printed.

Memory estimates read the GGUF's KV head count, key and value dimensions, attention
layers and recurrent state sizes. The first-run Qwen3.8 27B offer uses its published
[text configuration](https://huggingface.co/unsloth/Qwen3.8-27B/blob/main/config.json):
64 layers, 16 full-attention layers, 4 KV heads, and 256 values per head. Its 48 linear
attention layers hold fixed recurrent states instead of growing token caches. Q8 stores
34 bytes per 32 values, including its scale. Model weights, prediction-head weights and
cache, recurrent states, and compute buffers are counted separately. Runtime estimates
remain approximate; measured fit records take precedence.

What makes this part worth having is the lifecycle, not the launcher. Every model server on
a machine goes through one manager: it is written down *before* the process exists (the
record carries the port, the model and the owner; the pid is filled in when the server
answers, and a start that fails is forgotten), one set of settings is served per port and a
lease that asks for others is refused with the field that differs named, a server already
serving what was asked for is adopted rather than started again, a server the record does
not know is reported as somebody else's and never killed, and the backend launches nothing
without the manager's lease in hand -- so an untracked server cannot come out of the
library at all. What each model scored best with (`poolhouse-serve profile`) is what a
lease is built from, so serving and asking use the numbers that were measured rather than
remembered. The commands below are the surface of that.

From a shell:

```
poolhouse-serve up Qwen3.8-27B-UD-Q3_K_XL.gguf --context 256k --kv q8_0
poolhouse-serve up hf:unsloth/gemma-4-E4B-it-qat-GGUF/gemma-4-E4B-it-qat-Q4_K_M.gguf
poolhouse-serve status
poolhouse-serve down Qwen3.8-27B
```

**`down` frees the card.** `poolhouse-serve down [LEASE|PORT|MODEL]` and the app's Stop and "Free the graphics card" buttons are one
function, `serve.freeing.free`: it ends every lease on the servers it names (nothing named is every server of this machine),
whoever holds each one (a hold of `up`, a process that took a lease from the broker itself, or only a record) and whether or not
the holder still runs, stops the server through the broker, and says each lease it freed with its holder's pid
(`freed lease 1a2b3c4d of pid 4242 (the app), whose process had ended`). It reaches this machine's broker, records and holds and
nothing else: a lease of the lease table that is no server here is not touched. A server is said to be stopped only once its
process has ended; one left running, by a refusal of the broker's, is said to be running, with why, and the command exits non-zero.
A person's `down` (and the app) cuts off a holder that still runs, and a request that never ends. An agent's `down` never takes a
server from under a holder that still runs or a request in progress, and never signals the holder of an `up` it did not take (one
asked under its own name from its own worktree and branch is its own): it leaves them, names who holds them, and exits 1; a holder
whose process has ended never counts as one. The app's request waits at most 10 s for each `up` holder to end and `stopping.END_WAIT_S`
for each server, one after another. `public.down`, which `backlog_keep` uses, stays the library's release of one's own lease (the server
stops when no other lease uses it), not this one.

**A context nobody names is 1,048,576 tokens split over the slots, no slot over 524,288, or less where the machine or the model holds less.** Spare slots are opened, up to 8, to reach the baseline while no session loses context; a server already up without them is still reused. An agent's own `up --context` is not taken. The fit under it: `up`, `serve()`, `public.up`, the Fleet app, the local agent, the
coding harnesses and `plan` ask one function, `serve.suggest.largest_fit(model, machine=None, *, slots=1, kv, draft)`, and it
answers per slot: the model's trained window (read off the GGUF header) as the ceiling, and as the floor the memory the
machine can give a model, which is the unified-memory GPU limit on Apple silicon and a card plus RAM elsewhere (less the
system's reserve, rated yellow, below 95%, or better). The machine is counted as idle, so the same model gets the same answer
whatever else is running, and the broker is what makes a lease wait for memory another lease holds; a limit set with
`poolhouse-serve limits` is honoured. A server spec's `context` of 0 means "fit" and is answered where the server is leased
(`serve.fitted.fitted`), so no caller carries a context of its own; a context given is used as given. Slots are the caller's
demand and default to one, as in llama.cpp, with `escalate` growing a running server; `suggest.slots_that_fit` says how many
slots of a context the memory would hold. Nothing stands in for a number that cannot be derived. An MLX model is fitted the same way from its own `config.json`
(`max_position_embeddings`, read as `decide.window` reads it; the cache is sized at the width MLX stores it), a model not on this
machine from the Hub's config before anything is fetched (`serve.mlxfit`). A model that reports no window (a header with no
`<architecture>.context_length`, a config with no `max_position_embeddings`, a file that is not a model, a GGUF not yet fetched, a
Hub config that cannot be read) is refused naming what is missing, and the person passes `--context`. One slot is the only fixed default, as in llama.cpp. A measured profile's context and
slots were measured for one workload, so `up` applies them only when `--workload` names it and says so otherwise; the profile's
build, draft, cache type and flags still apply. `poolhouse-models fit MODEL` with no `--context` costs exactly what `up` would
serve, and `poolhouse-serve up` prints the line that says what was chosen and what it needs.

**`up` is a lease from the broker, and nothing else starts a server.** The command resolves
what was asked (the measured profile where there is one, the shape the broker would use
where there is not, and it says which), then asks the machine's broker for a lease with that
shape and holds it in a small detached process that outlives the terminal. The broker does
the rest: it estimates the memory (weights, KV cache at that context and cache type, draft
head, runtime), **queues** the lease behind the others when memory is short (`up` prints
`queued, #N of M: ...` and waits; `--no-wait` returns with the lease queued, `--patience`
bounds the wait), **refuses** a shape that cannot fit even on an empty machine with one
line (what it needs, what a model may use here, the longest context that does fit, and the
command a *person* runs to raise the limit, `poolhouse-serve memory --for MODEL --ctx N
--apply`; nothing ever raises it for you), and **picks the port**. `--port` is a request:
the broker uses it when it is free and picks another when it is not; a port held by another
process is never killed or fought over.

**Memory, the model slot and the GPU are the node's.** A server about to start is a lease of the node's table
(`docs/node.md`, "Leases") tagged `server.<port>`: the memory it is estimated to take and a model slot named
`serve:<file name>@<port>` (a task worker's slot has the model's name, so the two never meet), bound to the server's process, so
the lease ends with the server, whoever held it last. The node keeps the machine's budget, 95% of what `poolhouse.hub.room` allows,
which the broker writes to the node's `lease-config.json`; it queues a start that does not fit beside the servers up, and refuses
one that never could. A server another program started is counted in the same table (`unmanaged.<port>.<pid>`, in steps of
256 MiB) until its process ends. A training run's `gpu-training` claim is the GPU of the table, and every generation request to
a server on the registry is a quiet lease of the GPU (of the request line of a `cpu` server), so one piece of work uses a device's
compute at a time whichever process asks. `poolhouse-serve queue` shows the requests in line. The broker renews the leases it holds
every thirty seconds and takes one again for a running server the node holds none for.

The broker waits on every server it started (`poolhouse.serve.children`), so none is left defunct for a process scan to count as
running compute: one it stops, one evicted for room, and one that dies on its own (found within a second, taken off the record and
its memory given back). Each exit is kept with its status (`killed by SIGKILL`, `exited with status 1`) in `Broker.snapshot()["exits"]`
and `poolhouse-serve queue`, a death nobody asked for is said in the broker's log, and a server that was not the broker's child (one
adopted after a restart) is the business of the process that started it.

`up` for a shape that is already held adopts that lease (no second server). `status` lists
the leases (id, model, context, port or queued, holder pid, memory, since) above the
servers, `--json` gives a script the same, and it exits non-zero when nothing is serving.
`down [LEASE|PORT|MODEL]` releases the lease; the server is stopped only when no other
lease uses it, and says when one still does. `--idle 10m` (default: `poolhouse-serve limits
--idle`, else held until `down`) releases the lease once the server has been unused that
long. A server is stopped or replaced only when nothing is shown to use it: no record names a
live holder, no request is on it, and what cannot be read counts as use. `down PORT` run by a
person stops it; run by an agent, a server others hold is left running. Every stop is written
to the activity log with who asked and why: `poolhouse-log tail --kind model.stop`.
`poolhouse-claude`, `poolhouse job` and `agent start` take their servers through the
same broker. The low-level start (`ServerManager`, `LlamaServerBackend.start`) needs a
`Lease`, and a `Lease` cannot be made outside the broker's grant (`poolhouse.serve.grant`):
calling it by hand raises `NoGrant`. `tests/test_serve_no_bypass.py`, the hard
`server-starts` gate in `scripts/budgets` and the bash guard (`scripts/hooks/claude-bash-guard`
refuses `llama-server` by hand and any `up` flag that would skip the lease) keep it that way.

From Python:

```python
from poolhouse.serve import serve
from poolhouse.client import Client

with serve("model.gguf", port=8899) as server:
    client = Client(server.base_url)
    client.assert_grammar_support()          # fail now if constrained decoding is broken
    print(client.chat([{"role": "user", "content": "hello"}]).content)
```

`serve` adopts a healthy server that is already running rather than starting a second one,
and leaves an adopted server alone on exit. It only stops what it started.

**Embedding it in another program.** Importing `poolhouse.serve`, `poolhouse.client` or
`poolhouse.fleet` prints nothing, opens no socket and writes no file. State goes under
`POOLHOUSE_HOME` (default `~/.poolhouse`) and the cache under `POOLHOUSE_CACHE`; set both
before the first call to keep everything inside a directory the program owns. `ServerManager`
reports through the `poolhouse.serve` loggers, or through the `say=` callback `lease` takes. A
`ServerManager` is a context manager: `with ServerManager() as manager:` stops every server
it started when the block ends and leaves adopted ones running, and `manager.close()` does
the same. A manager is safe
to call from several threads (one lock per port).

A server a `ServerManager` starts stops when the program that started it ends: at exit, on
SIGTERM, SIGINT and SIGHUP (the handler a program already had still runs first), and, when the
program is killed outright, through a small watchdog process that stops the server's tree once
its host is gone. Nothing is registered at import; the first server a process starts installs
the exit hook and the handlers. `ServerManager(stop_on_exit=False)` leaves the servers running,
and `poolhouse-serve up` does that itself, since it exits and the server is meant to stay. The
first lease a manager makes also stops every server on the machine whose leasing process has
gone, but only one whose record proves the pid is still that server (its start time and a
digest of its command line). Server logs under `POOLHOUSE_HOME/logs` are kept to 60 files, 256 MB
and 30 days across every port (`POOLHOUSE_LOG_FILES`, `POOLHOUSE_LOG_MB`, `POOLHOUSE_LOG_DAYS`;
0 is no limit). A server is started without this process's tokens and keys in its
environment; one that downloads weights is given the Hugging Face token the credentials
resolve to and nothing else (`docs/credentials.md`).

**One serving per port, written down once.** llama.cpp serves a model one way at a time, so
two parts of a program that lease it differently are not two clients of one server:
whichever leases second finds a mismatch, stops the first and loads the weights again. A
`Serving` is every server setting in one object and `Serving.lease()` is the only place it becomes
`serve`'s arguments, so the two cannot drift apart. `slot` starts the server on the first
ask, holds it per port for the process, and hands each caller a `Client` pinned to a slot of
its own -- so several conversations at once do not reprocess each other's context.

```python
from dataclasses import replace

from poolhouse.serve import Serving, slot, draft_for, projector_for

model = "hf:unsloth/gemma-4-E4B-it-qat-GGUF/gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf"
serving = Serving(model=model, port=8080, slot_context=131072, cache_type="q8_0",
                  draft=draft_for(model, "auto"),      # the head shipped beside the weights
                  draft_n_max=4, reasoning_budget=0,   # measured, not remembered
                  mmproj=projector_for(model, "auto"), # so the model can see
                  build="unsloth")                     # a head mainline will not load

client = slot(serving, index=request_number, n_predict=16384)

crowded = replace(serving, slots=4, slot_context=32768)   # four conversations at once
```

A model that ships a vision projector is served with it. A pull of a GGUF build fetches the
projector of the same commit. A start that names none loads the one of the model's own
revision when it fits in the memory no server is admitted against, so a server that fits
without it is never turned away by it. A projector belongs to a model when its file name names
that model, or when it is a plain `mmproj-F16.gguf` beside builds of one model only.

llama.cpp serves a model with a projector without prompt reuse (`--cache-reuse`) and context
shift. A lease that asks for prompt reuse, as the coding launchers do, therefore gets no
projector unless it asks for pictures:

| Ask | `poolhouse-serve up` | `ph.serve.up` and `ServerSpec` |
|---|---|---|
| pictures, with prompt reuse off | `--mmproj auto` | `mmproj="auto"` |
| a projector of your choice | `--mmproj PATH` | `mmproj="PATH"` |
| text only | `--mmproj none` | `mmproj="none"` |
| the default | nothing | nothing |

A projector asked for is counted as the server's memory. A server somebody holds is never
restarted to add or remove one: a lease that differs gets a server of its own when there is
room. A start that cannot have the default projector serves text only and says why.

A serving holds one slot unless it is asked for more, and that slot gets the whole context.
`slots=N` divides the same memory between N conversations, each with its own KV cache. A
lone slot is given the model's own trained window when the room allows it, read off the
GGUF header; a context asked for past the trained window turns on YaRN position scaling by
itself and says so, because past the trained length the positions are the part that goes
wrong first. `poolhouse-serve escalate --port 8080 --add 2` grows a running server's slots
in place and carries its conversations across, so the next person does not cost the ones
already talking a cold reload.

`draft_for` and `projector_for` answer 'auto' the way `poolhouse-serve up` does -- a lease
built by hand has to resolve what the CLI resolves for itself -- and each says out loud why
it found nothing rather than serving undrafted or blind in silence. `release_all()` lets go
of every held server; `on_disk()` says which ports are up.

A port already serving something else is refused, with the field that differs named —
the model, the number of slots, or the context each slot gets. Adopting a server started with
the wrong settings hands back a lease that cannot do what was asked of it.

### Who holds a server, and why

Every lease records a **reason** (one line) and a **requester**, and the broker records the rest
itself from the process that took it, so nothing about who or where depends on what the caller
says:

| recorded | from |
|---|---|
| reason | `poolhouse-serve up MODEL --for 'text'`; the `--for` of `poolhouse-claude`, `poolhouse-codex`, `poolhouse-chat` and `poolhouse-workspace agent start`; `$POOLHOUSE_LEASE_FOR` (which leads the reason when the caller also gives one); the reason an in-repo caller passes (`broker_wire.lease(..., reason=)`, `ServerManager.lease(..., reason=)`, `serve(..., reason=)`). A lease with none reads `(no reason given)`. |
| requester | the workspace agent name (`$POOLHOUSE_WORKSPACE_AGENT`) when one is set, else the program that took the lease |
| process | the connecting pid and its start time, and the command lines of it and up to three parents, with tokens, keys and `--password`-style values masked |
| place | the working directory and the git worktree and branch it sits in |
| time | when the lease was taken |

A holder that joins a server already up (a second `up` for the same shape, or another lease
for the same model) is recorded with its own reason, so every holder of a server is listed.

A server that refuses this build's key (its settings routes answer 401 or 403, as one an earlier
build left up does) is never shared. When nothing but the server itself holds it and no request is
on it, the next start or lease for its model, or for its port, stops it, starts a new one and says
so in one line. While a lease holds it or a request is on it, a launch of its model fails at once
and names the lease. A server the record does not prove Poolhouse started is left running.

```
poolhouse-serve status            each lease with why, who, where, and the others using its server
poolhouse-serve leases [--json]   every server the broker holds, each holder with the above
poolhouse-serve queue             holders and waiting asks, with reason and requester, and how each server that ended did
poolhouse-serve history [--model NAME] [--since 2026-10-01|3d|2h] [--json]
```

When a lease ends (released, dropped, or its process gone) a row goes into a graph kept beside
the lease record (`lease-history.ladybug` under the state root): one `lease` node with the
model, reason, requester, branch, worktree, when it was taken and ended and the duration, joined
to a `model` node and a `branch` node. `history` reads it back.

### Making room for a model (Apple silicon)

A model, its KV cache and its compute buffers must fit under `iogpu.wired_limit_mb`, which is
about 75% of installed memory until it is raised. `poolhouse-serve memory --for MODEL` works out
the limit one model needs and what that leaves for the rest of the machine:

```
poolhouse-serve memory --for Qwen3.8-Flash-Next-UD-Q4_K_XL --ctx 262144 --kv q8_0
```

* `--for MODEL` takes an installed model's id, name or path; `--ctx N` is the context in
  tokens (default 131072), `--kv q8_0|f16|q4_0` the cache type (default q8_0), `--no-mtp` leaves
  the multi-token-prediction head out (it is on by default).
* It counts, from the GGUF header: the weights, the KV cache at that context and cache type,
  the recurrent state, the compute buffers, and a safety margin of the larger of 2 GiB and 3%.
  The MTP head shares the main model's weights and cache, so only what it adds is counted: its
  own file when it ships separately, its layer's share of the KV cache, and a compute buffer.
  The output says which was counted.
* The rest of the machine always keeps at least 8 GiB, so the limit never goes above installed
  memory less 8 GiB; a model that does not fit is said so, with the longest context that would
  and a table of context against what it needs and what it leaves. Leaving under 12 GiB is
  allowed with a warning that the rest of the machine may swap.
* The parts that grow with use are shown apart and are ordinary host RAM, not wired memory: the
  prompt cache (`--cache-ram`, default 8192 MiB, capped), context checkpoints (32 per slot) and
  the ngram-mod table (fixed, 16 MiB). The `ngram-cache` dynamic file has no size option in
  llama.cpp. `--cache-ram MB` sets the prompt-cache cap used in the estimate.
* Poolhouse reads the limit and sizes every fit and lease by it; it never changes it. Changing
  `iogpu.wired_limit_mb` needs administrator rights, and nothing in Poolhouse asks for a password,
  shows a system dialog or runs `sudo`, so there is no `--apply`, `--persist` or `--reset`. The
  Models screen shows the same plan (a "Device memory controls" panel): choose the model, context
  and cache type, and it says what the model needs and whether it fits under the limit now.

### IQ quantisations on Apple silicon

A lease for an IQ-family GGUF (IQ1_S, IQ1_M, IQ2_XXS/XS/S/M, IQ3_XXS/XS/S/M, IQ4_NL, IQ4_XS)
on a Mac with an arm64 CPU goes ahead with one warning per process: it MAY be slower and less
accurate than a K-quant of the same model on Metal, the evidence is thin, and the K-quant
builds of the same model found on disk are listed. Each such lease also emits a sentinel event
`serve.iq_warning` (model, quant, who) and marks its lease record, and `poolhouse-serve status`
shows a `WARNING` line for the server while it runs. Linux, Windows, CPU-only leases
(`n_gpu_layers` 0) and engines other than llama.cpp are never affected.

`POOLHOUSE_IQ=block|warn|off` (default `warn`) and `poolhouse-serve up --iq block|warn|off`
set the mode, and `iq=` on `ServerManager.lease` and `serve` does the same for one lease.
`block` refuses with `BlockedQuant` (`up` exits 3); `off` gives no warning and records nothing.

**Evidence, and its limits.** Qwen3.8-Flash-Next answering `plain` with thinking on and no
draft head on Metal (`docs/architectures/qwen4exp.md`, `docs/report-2026-09-23.md`):
`UD-IQ4_XS` took 70.1 s a question at 54% F1 over ten questions, `UD-Q4_K_XL` 43.7 s at 64%
over nine. That is one model, one machine, one run each. The same report points the other
way or shows the noise: the identical `UD-Q4_K_XL` asking also ran 27.6 s at 81% F1 over nine
questions; `UD-IQ4_XS` `plain` thinking on over 34 questions ran 40.0 s at 59% (65.1 s at 55%
in another run); `UD-IQ4_XS` `plain+tight` with thinking off scored 85% F1 at 36.6 s over nine
questions, the best F1 the K-quant reached too. Run-to-run spread on one configuration is
larger than the gap in the pair. The IQ4_XS build is 87.6G against 104.0G. No other
IQ against K-quant speed measurement exists in `docs/model-ranking.md`, `docs/fit.md` or the
bench store code. `docs/experiments/iq-vs-kquant-metal.md` is the pre-registered protocol
that settles it.

**How a file is judged IQ** (`poolhouse.serve.quant_guard.iq_quant`, header only): its
`general.file_type` is an IQ type, or IQ tensors hold more than half of the weight bytes over
all shards. One IQ tensor does not make a file IQ: an unsloth `UD-Q4_K_XL` carries an IQ4_NL
lookup table of about a quarter of its bytes. The file name decides only for a model that is
not a file here yet (`hf:` references). The check runs in `ServerManager._start_server`, which
every lease passes (`lease`, `serve`, `up`, the Broker's `start` and ask paths, bench, fleet,
ingest, the guard judge).

**The mode is the person's.** No tool, request or model can change it. `serve_up` (MCP and
chat) rejects an `--iq` word in `extra`, reports a strict refusal instead of starting a
process, and `up` takes no abbreviation of its flags. The Broker wire drops an `iq` option, so
a broker uses its own `POOLHOUSE_IQ`; a client's strict mode is applied in the client before the
call, and a client's `off` or `warn` never reaches a broker. A spec or ask carrying `iq` is
refused. `suggest`, `recommend` and the chat default rank an IQ build after an otherwise equal
build on Apple silicon (a tie-break, never an exclusion) and its note says it may be slower on
Metal.

### Thinking, per use

`poolhouse.client.thinking` decides whether a request asks the model to think, from the
person's `POOLHOUSE_THINK=off|on|auto` (default `auto`). Decisions (the decide, judge and guard
logprob paths) never think. Agent turns and short answers think only when the person sets
`on`; under `auto` a prompt thinks only when it contains a phrase that asks for reasoning
("think step by step", "show your reasoning") or the use is `reasoning`. The agent loop and
the logprob decider send the family's template flag (`enable_thinking` for Qwen and Gemma,
`reasoning_effort` for gpt-oss) accordingly, and `poolhouse-serve up` prints the policy.
`poolhouse-chat` sends `think=False` on every turn itself; a `/think` command and `--think`
there, and the policy's header line, are not wired (chat.py was out of bounds for this
change). A bench run's thinking is recorded as its thinking column (`--reasoning-budget`).

### The settings a model scored best with, for one kind of work

The `Serving` above was typed out by hand, and every value in it came from a bench run
somebody remembered. A **profile** is those settings written down instead: one record per model
file **and workload** of the serving and the asking that measured best, and the row of the
store that set it. `poolhouse/data/profiles.json` ships them and `~/.poolhouse/profiles.json`
(`$POOLHOUSE_PROFILES_FILE`) layers this machine's own over them, exactly as `fit.json` does.

There are three workloads, because the best settings depend on what the model is doing:
`ask` (tool-calling over a graph), `ingest` (documents into JSON under a schema) and `chat`
(prose, under no schema). A tool call is mostly JSON skeleton and repeated key names, so a
draft head guesses it right most of the time; free prose it guesses wrong, and every wrong
guess costs a verification pass. `--for` says which record is wanted, and the graph asking
is what it means when nothing is said.

```
poolhouse-serve profile
poolhouse-serve profile Qwen3.8-Flash-Next-UD-Q4_K_XL-00001-of-00004.gguf
poolhouse-serve profile Qwen3.8-Flash-Next-UD-Q4_K_XL-00001-of-00004.gguf --for ingest
poolhouse-serve up model.gguf --profile --workload ingest
python -m poolhouse.bench report --profile
```

```
Qwen3.8-Flash-Next-UD-Q4_K_XL-00001-of-00004.gguf
  for         ask -- tool-calling over a graph
  serve with  --context 32768 --draft mtp-…-Q4_K_M.gguf
              --spec draft-mtp --spec-n-max 4 --kv q8_0 --mmproj auto --reasoning-budget 0
              and -ub 2048 --spec-draft-p-min 0.5 -- llama-server's own, passed by --profile
  measured at --parallel 2, 16384 per slot
  per request draft 4 ahead, greedy -- sent with each call, where the build takes it
  ask with    tight + batch + kinds + summary + greedy
  measured    80% F1 (89% recall, 77% precision) at 26.7 s/question over 100 question(s)
              2026-09-02, Mac, from `Qwen3.8-Flash--all-plain-kv-q8_0-rb0`
```

A record has a **startup half** and a **request half**. The build, the draft head file, the
cache type, the context and the slots are what a server is told once; the draft depth, its
confidence floor and the sampling ride on each call, so one served model can guess four
tokens ahead for a tool call and two for a document. A build without llama.cpp's
per-request speculative override ignores those fields and serves the depth it was started
with, which is the one on the `serve with` line; a server that refuses them is asked again
without them and says so.

Ask for a workload nothing has measured and the graph-asking record is served, with a
`note` saying which workload measured it and which one it was asked for — never silently.

Another record in the same file is asked nothing like it, which is the point. Where a model
measured better on a short offer, more turns and its publisher's own sampling, its `ask with`
line reads:

```
  ask with    tight + few + rounds 20 at temperature 1.0 / top-p 0.95 / top-k 20
```

Because no two models want the same settings. Flash-Next answers well with its MTP head at four,
a q8_0 cache, its thinking off, `-ub 2048`,
`--spec-draft-p-min 0.5` and three ways of asking at once; gemma-4 wants its thinking left
on, a different head at two, and none of those flags. Written as defaults each would be
wrong for the other. Written per model they are what they are — and each record names the
row of the store that measured it, on which machine and on what date, so a person can tell
a measurement from a habit.

From Python, both ends read the same record:

```python
from poolhouse.serve import profile_for, slot
from poolhouse.graph.conversation import converse

found = profile_for("hf:unsloth/Qwen3.8-Flash-Next-GGUF/Qwen3.8-Flash-Next-UD-Q4_K_XL.gguf",
                    workload="ask")
config = found.config(port=8080, n_predict=16384)
client = slot(config, index=request_number)
answer = converse(question, graph, client, asking=config.asking)
```

`Profile.config()` is a **`Config`**: everything in one object, in three sections that
different code reads. `config.serving` is the `Serving` the server is leased with,
`config.asking` is an `Asking` — how `converse` is called — and `config.talking` is a
`Talking`, what the `Client` is built from. `config.lease()`, `config.asking` and
`config.client()` are the only places each becomes arguments, and
`config.over(cache_type="f16", few=True, temperature=0.7)` lays a knob over it, routed to
the section that owns it rather than to whichever call takes `**kwargs` next.

Hand the same config to the bench (`bench.served(config, ...)`), to a page
(`AskRoutes.config`, and `client_on_slot()` hands out a slot of it) and to `slot` and they
lease one serving and ask one way by construction. Three places each building their own from the record is how a knob about the
asking reached `Client.__init__` and took an 87G load down with it, and how two of them
could lease one port two ways — which llama.cpp answers by stopping the server and loading
the weights again.

`Asking.for_model(name, workload=...)` is the way that model measured best at that work, and
`Profile.asked()` is the same record's. A model matched only by family (the same weights at
another quantisation) comes back with `note` saying so. A rewrite from a run that predates
asking records keeps the asking of the record for the same file, never another
quantisation's.

Nothing writes a record by hand. `python -m poolhouse.bench report --profile` takes, per model **and
workload**, **the fastest row whose F1 the questions could not tell apart from the best** — among that model's
longest runs, held is `score.held_up`, the two 95% bands overlapping — and writes the build,
head, cache, thinking, context, asking and sampling it was served and asked with, saying in
the record which row it was. Best F1 alone would trade real seconds for a hundredth of a
point the questions cannot see; ranking *models* is still F1, because that is a different
question. The two things a kept run cannot see (llama-server's own extra flags and the
vision projector) are carried from the record already there rather than erased.

The asking a record carries is the whole asking: `tight`, `batch`, `single`, `few`, `kinds`,
`summary`, `rich`, `terse`, `reach` and `rounds`, plus the sampling — so a model measured on
three tools, twenty rounds and its publisher's temperature is served and asked exactly that,
while the next model in the same file is asked the opposite. One asking per model and
workload, and every one of them a number somebody paid for.

**Every load preflights first.** Before a process starts, `LlamaServerBackend.start` checks
that every shard of the GGUF is present and complete (an `hf:` reference is resolved through
the Hub cache the way `poolhouse-models files` reports what is already on this machine), that
`general.architecture` is one this build reads, that the weights plus an estimated KV cache
fit what `poolhouse-setup` says this machine may use, and that every flag the spec would emit
is one the build accepts — one fast read of a GGUF's own header, never the tensors, so a
fault that used to surface at the far end of an 87G load surfaces before anything is
spawned. `poolhouse-serve up --preflight-only` runs the same report and exits 0 or 1 without
starting or adopting anything; `poolhouse-models fetch hf:owner/repo/file.gguf` downloads
every shard of a build into the same cache ahead of time (the standard Hugging Face hub cache,
`blobs/<digest>` with a `snapshots/<commit>/` link, the same one `hf` uses; the file a server is
started on is that snapshot link, and sentinel's pin from the pull is kept on the blob it points
at), so a benchmark's timed window never pays for the download. The decider's, the weights views' and the drafters' copies are taken in by `poolhouse-models adopt plan` then `run` (`docs/model-discovery.md`, "Adopting the models kept outside the cache"); the speculative engine's quantized DFlash and MTP drafters are kept there as `poolhouse-derived/...` repositories, keyed by the source repository and commit. A lease also records `load_s` (and `warmup_s`, from one short
completion sent right after the health check, so the first *measured* question is not the
one paying for shader compilation) — both show up in `poolhouse-serve status --json`, and the
load timeout itself scales with the weights on disk (`60s + 1.5s/GB`, floor 300s) rather than
racing a fixed clock against whichever model is biggest.

**How many people fit** is a measured number, not an estimated one. The preflight's KV
estimate reads the GGUF header, and the header does not say enough: gemma4 slides a
512-token window on some layers and shares one cache across its last eighteen, gpt-oss
slides a 128-token window on every other layer, and Qwen3.8-Flash-Next keeps a token cache
on one layer in four and a fixed state per *sequence* on the other three. Counting every
layer as full attention is wrong by a different multiple for each of them. llama.cpp prints
exactly what it allocated at load, and that is what is recorded:

```
poolhouse-serve fit model.gguf --measure --context 32768
poolhouse-serve fit --room 24G --per-user 8192 --per-user 65536
poolhouse-serve fit --room 110G --room 24G --plot docs/fit.png --write docs/fit.md
```

`--measure` serves the model once with `-lv 4` (the library's own load lines are
LOG_LEVEL_TRACE, so the server's default verbosity of 3 prints none of them), reads the
`llama_kv_cache`, `llama_memory_recurrent` and compute-buffer lines out of the log the
backend already writes, stops the server, and keeps two numbers: **bytes per token of
context** and **bytes fixed per sequence**. Those compose in both directions -- how many
users fit at a context, and the longest context a given number of users can each have.

`--plot FILE.png` (or `.svg`, `.pdf`) draws two panels over the same records. The first is
how many users fit against the context each one gets. The second is the one worth having:
memory against users at one context, each line starting at zero users -- where its height is the
model sitting there with an empty cache -- and climbing by exactly one user's worth of cache
per step. That is what makes a heavy model with a cheap cache comparable to a light one with
an expensive cache: Qwen3.8-Flash-Next is large and its KV is tiny, so it starts high and
barely rises, and the picture shows where it overtakes a small model whose cache costs eight
times as much a token. Familiar card sizes (6, 8, 12, 16, 24, 32, 48, 64, 96, 128 GB) are
drawn faintly behind, and each `--room` in force is drawn across it, so the chart answers
"what would I need" as well as "does it fit here". `--room` is repeatable -- the first is
solid, the second dashed. `--at N` sets the context the second panel charges at (default
32768). The legend carries each model's arithmetic in full: `87.2G + 0.14G/user at 32k`,
which is `Fit.line(context)`, the pair of numbers every line is drawn from. Drawing needs
matplotlib (`pip install 'poolhouse[plot]'`); nothing else here does, and `python -m poolhouse.bench
show --plot` deliberately still writes hand-built SVG with no library so it opens on a
machine with no packages. With `--write` alongside, the page embeds the picture beside it.

`--ui` puts the same two panels up as a page you can move, which the picture cannot be:
a room slider (this machine's, the familiar card sizes, or a number you type), a per-user
context slider from 1k to 256k, a users slider, a checkbox per measured model, a cache-type
select and a drafted toggle where both records exist -- and every drag redraws both panels
and a table saying, per model, what it costs loaded, what a user costs at that context, how
many fit and the longest context the chosen number could each be given. The second panel's
x range follows the models on screen and takes a drag or a wheel to zoom, because the static
picture's did not: one 2B model that fits 250 people flattened every other line in it.
Hovering either panel lights the model's row and says its exact numbers at the cursor. It
serves on loopback and opens a browser at it:

```
poolhouse-serve fit --ui
```

The fleet app shows the same view under **Fit**, at `/ui/fit`, from the same two routes --
`/ui/fit.json` hands over the records worked out for the room and the head count the sliders
stand at, so every number on the screen is the one `poolhouse-serve fit` prints. A sibling
tab, **What it cost to be
right**, draws `python -m poolhouse.bench show --rates` the same way: accuracy against wall clock,
tokens paid for, or KV and runtime, with the Pareto frontier joined -- nothing on it is both
more accurate and cheaper, so choosing among those points is choosing a budget. Both pages
are hand-drawn SVG with no library and no CDN, so they open on a machine that has never been
online.

The records are the single source of truth, in `src/poolhouse/data/fit.json`, keyed by the
model file's basename, the cache type and the guessing-ahead kind; `~/.poolhouse/fit.json`
layers a machine's own measurements over the shipped ones, and `--measure` says which of the
two it wrote to. Without `--measure`, `fit` only reads -- nothing is served and no GPU is
touched.

**Guessing ahead** comes in two shapes and `--spec TYPE` chooses. A *draft* kind runs a
second small model — `--draft auto` finds the `mtp-` head a repository ships, wherever the
publisher put it, and `--draft-ngl` decides how much of it goes on the GPU (without which it
may run on the CPU, and a draft slower than the model it guesses for is a loss). An *n-gram*
kind runs no second model at all: it proposes tokens by looking up sequences already in the
prompt, which suits work that copies from its context and costs no weights and no memory.

Where the n-gram table lives depends on the kind. `ngram-simple`, `ngram-map-k`,
`ngram-map-k4v` and `ngram-mod` keep none — the lookup is over tokens already in memory,
and nothing touches the disk. `ngram-cache` is the exception: `--lookup-cache` is written as
it generates, so what was learnt answering one question can speculate the next.

### Multi-token prediction

A model is served with multi-token prediction (`--spec-type draft-mtp`) whenever it has a
prediction layer and the build can use it, through `ServerManager.lease`, `serve()`, the
Broker and `poolhouse-serve up` alike. The lease says what it did: `ServerInfo.mtp` is
`embedded`, a head's file name, or empty, `ServerInfo.mtp_note` is the one-line reason, the
lease record keeps both, and `poolhouse-serve status` prints the head with the share of
drafted tokens the model kept (read from the server's `/metrics`).

Where the layer comes from, in order:

1. **The weights carry it.** Tensors named `blk.N.nextn.*` in the GGUF (Qwen3.8-27B,
   Qwen3.5-2B-MTP): `--spec-type draft-mtp` and no second file.
2. **A head file beside the weights.** `hub.heads_for` lists the `mtp-` files in the model's
   own Hub repository (any snapshot, `MTP/` folder) or the same folder on disk; a head that
   borrows the target's embeddings (`shared`) counts only when the serving build is a fork
   that loads one. Among those, the `Q8_0` head, else the smallest, whose header passes
   `serve.mtp.mismatch`: same architecture, embedding width, block count (or one more),
   tokenizer model and prefix, vocabulary size, and a prediction layer in the head.
3. **Trust.** A head from any other repository is not used unless sentinel holds a pin a
   download made for it (`source` other than `first-use`; a file a person approved is `approved`). A head the default picks is
   checked against its sentinel pin before the weights load; a mismatch quarantines it as it
   does a model, and the lease goes on without it. A head named with `draft=` is checked the
   same way and a mismatch refuses the lease.

Served without, with the reason in `mtp_note` and the log, never as a failure:

| reason | why |
| --- | --- |
| `POOLHOUSE_MTP=off` (also `0`, `no`, `false`, `none`) | the machine-wide opt-out |
| `ServerSpec(mtp=False)`, `Serving(mtp=False)`, `up --no-mtp`, `up --draft none`, `up --spec none` | the per-lease opt-out |
| `--spec-type` has no `draft-mtp` in this build's `--help` | the build cannot |
| `draft`, `spec_type` or tree decoding already chosen by the caller | the caller's choice stands |
| `slot_save_path` set, or a lease that may escalate | slot save writes the target's cache and tokens only (`llama_state_seq_save_file(ctx_tgt, ...)`), so a restored slot would draft from nothing |
| embedding server, MLX engine | nothing to draft |
| the server exits while loading with the head | started again without it for this lease, and not tried again for that model and build in this process |

The guard's judge lease (`guard/native.py`) asks for `mtp=False`: it reads the probabilities
of one token (`max_tokens=1`), so there is nothing to draft, and in the build checked
(`b11380`) tokens accepted from a draft carry no `logprobs` (`TODO: set result.probs` in
`server-context.cpp`), so any scoring that reads more than the first token must not be
served drafted. The bench's no-head arms and `python -m poolhouse.draft`'s `none` arm set `mtp=False` too, so
a baseline is a baseline.

#### What has been measured

Draft depth: a model whose architecture is in `serve.mtp.DEPTH` is started at that depth
unless the lease names one; every other model gets the server's own default (3). The table
is `gemma4: 2` only.

Measured on this repo's own runs (`python -m poolhouse.bench` store, 2026-09-01 to 2026-09-06, Mac;
`docs/report-2026-09-23.md`, "Draft heads, per model", and `docs/llama-cpp-per-request-speculative.md`).
Speed is the head's seconds-per-question against the same model's undrafted run on the same
build; accept is the share of drafted tokens kept. A head cannot change an answer, so the F1
columns of the report are not evidence about speed. The report prints the build only for the
fit records (gemma-4: `3466812`, the per-request-depth patch on b10751; Flash-Next:
`92cedc867`, unsloth `b10715-mix-86bd2d3`); the draft rows carry none, and a `shared` head
loads only on the fork.

| model, head | depth | accept | speed against no head |
| --- | --- | --- | --- |
| Flash-Next UD-IQ4_XS, Q8_0 (shared or not) | n2 / n4 / n8 | 74-79% / 58-59% / 39-42% | 1.13-1.43x / 1.46-1.73x / 0.73-0.95x |
| Flash-Next UD-Q4_K_XL, shared Q8_0 | n2 / n3 / n4 | 86-87% / 79-85% / 72-78% | 1.25-1.51x / 1.24-1.48x / 1.27-1.32x |
| same | n5 / n6 / n7 / n8 | 68-73% / 61-62% / 59% / 54% | 1.29-1.51x / 1.28-1.60x / 1.14-1.74x / 0.99-1.07x |
| gemma-4-E2B, Q4_0 | n2 / n4 | 69-82% / 54-67% | 1.15-1.29x / 0.99-1.30x |
| gemma-4-E2B, per-request depth sweep (tokens/s) | n1 / n2 / n4 / n8 | 76 of 150 kept at n8 | 169.6 / 176.3 / 176.6 / 141.3 |
| gemma-4-E4B, Q4_0 / Q8_0 / BF16 | n2 / n4 / n8 / n16 | 66-71% / 50-57% / 30-37% / 16-20% | 0.99-1.09x / 0.85-0.94x / 0.64-0.75x / 0.56-0.66x |
| gemma-4-26B-A4B | n4 | 65-84% | no undrafted run: no speed |
| Qwen3.8-27B, own layer | | | no drafted run: memory records only |
| gpt-oss-120b / 20b, eagle3 (not MTP) | n2 / n4 | 42-65% | 0.71-0.82x, a loss; never selected by the default |

Reading it: depth 8 and above lost or broke even everywhere it was tried; gemma-4 is best at
2 (E2B flat from 2 to 4, E4B loses from 4 up), which is the one row of
`DEPTH`. Flash-Next has no single best depth in these runs (n4 beats n2 on IQ4_XS, n2 to n7
sit inside each other's spread on Q4_K_XL, the same depth varies 1.14-1.74x between runs),
so it keeps the server's 3, which lies inside the good range. The E4B gain at n2 and the E2B
gain are inside the report's own s/q noise. Head precision on gemma-4-E4B (Q4_0, Q8_0, BF16)
is within 3% at equal accept, and shared against non-shared Flash-Next is within 1%, so the
order "Q8_0, else the smallest" is not contradicted. No run compares an embedded layer with a
detached head.

Published or claimed elsewhere, not measured here (`docs/research/qwen38-flash-next-mtp.md`,
2026-09-01):

| source | what it says |
| --- | --- |
| llama.cpp #27836, M3 Max, Flash-Next IQ4_XS | 27.4 -> 37.2 tok/s (+36%, 89% accept) at n2; +42% (86%) at n3 |
| unsloth fork PR #144, B200, Q4_K_XL | 1.67x, 66% accept; bf16 and Q8_0 heads equal; concurrency 8 is 0.81-0.87x |
| a #144 comment, RTX PRO 6000 | 1.94x with the non-shared Q8_0 head, 8% faster than shared |
| unsloth `MTP/README.md` | 1.3-1.7x at low concurrency, n2, not for concurrent serving |
| #27836 thread, M5 Pro / M5 Max | -12% to +5% at n2-n3; +13-68% with n6 and `p-min 0.7` |
| #27836 thread, Vulkan and dual-GPU CUDA | 2-4x slower despite 85-95% accept, until #28123 (rollback) |

No in-repo run shows a multi-GPU or Vulkan loss, so there is no automatic off for them; the
opt-outs above are the remedy. Concurrency above one slot is likewise published only.

**Flash-Next on the managed build.** The tracked build `b11380` (`eec18f5d3`) contains the
qwen4exp MTP graph (`llama_model_qwen4exp::graph_mtp`) and the `blk.N.nextn.hc_head_*`
tensors, and has no `nextn_shared_target_tensors`, so it can run a head but cannot borrow the
target's embeddings: the default offers it the non-shared `mtp-...-Q8_0.gguf` only. Whether it
loads that head-only file as `-md` is not known without loading it. The one check, on a quiet
machine (loads the 87G model once per arm):

    python -m poolhouse.draft Qwen3.8-Flash-Next-UD-IQ4_XS-00001-of-00003.gguf --depth 2 --depth 3 --depth 4

An arm that cannot load prints the server's error; a loading head prints accept and speed
against the no-head arm, which are the first numbers for this build.

**A release lags master by an architecture or two.** Checked on this machine: the newest
homebrew bottle (`brew outdated` empty) reads `gemma4` and `qwen3moe` but not `qwen4exp`, so
Qwen3.8-Flash-Next exits with "unknown model architecture" on it. `poolhouse-serve build`
fixes that permanently rather than once: it clones or fast-forwards llama.cpp's own master
and builds it (`--from source`, Metal on macOS, CUDA or Vulkan on Windows/Linux when a
compiler is on PATH), or downloads the newest GitHub release with an asset for this machine
(`--from release`, the default with no compiler — most Windows installs). Either way the new
binary is trusted only once it answers `--help` and reads every architecture the build it is
about to replace did; only then does `~/.poolhouse/llama.cpp/current` — which `find_binary`
checks ahead of PATH and a login shell's `/opt/homebrew/bin`, though never ahead of
`--binary` or `$LLAMA_CPP_SERVER` — point at it. `poolhouse-serve build --check` reports the
installed build's commit and age without building anything; `--rollback` points `current`
back; `--persist` installs a weekly refresh (a LaunchAgent on macOS, a Scheduled Task on
Windows) that reruns it unattended — safe because a refresh that fails verification changes
nothing. `--adopt DIR` registers a flat build that already exists — a hand-built binary, or
a release someone unpacked by hand — as a managed build through the same verification,
without compiling or downloading anything; a compile already running keeps going regardless,
and only switches `current` itself once it goes on to verify. `poolhouse-setup` names the fix
directly when an architecture or a flag is missing. A one-off binary from somewhere else
still works: `poolhouse-serve up --binary /path/to/llama-server`.

`poolhouse-serve llama-cpp status|update|rollback|pin|list|prune` is the flow that follows upstream
with a pinned commit, a sandboxed compile, a smoke test before a build is trusted, and a pin
sentinel verifies every time the binary is found; see [llama-cpp-tracking.md](llama-cpp-tracking.md).

Verifying by architecture *name* is only as precise as the name: measured for real, a
build's `libllama` read `phi4` and looked exactly like a missing architecture next to a
build that had it — but master's own `src/llama-arch.cpp` defines no `LLM_ARCH_PHI4` at
all; `phi4` names a chat template (`llama-chat.cpp`), not a model architecture, and Phi-4
loads through the `phi3` architecture regardless. With a source checkout to read the real
names from, the comparison is restricted to them; without one, it falls back to guessing by
family prefix, the same as before.

**A release also renames flags**, and a flag the build does not have fails at the far end
of the load: `--draft-max` became `--spec-draft-n-max`, and llama.cpp 0.3.0 keeps the old
name only to say it was removed. So `up` asks the build what it accepts (`flags_of` reads
`--help`, cached per binary and mtime) and refuses before loading, one line per flag with
the nearest the build has — `this llama-server has no --draft-max; it has
--spec-draft-n-max`. `poolhouse-setup` lists every flag `ServerSpec` can emit that the
installed build lacks, and offers `poolhouse-serve build` as the fix; it says nothing when
the build answers them all. A build that prints no help is unknown, not empty, and is given
no opinion.

`ServerSpec(draft=...)` serves a small model of the same family alongside the large one: it
guesses several tokens ahead and the large model checks them in one pass, so a run they
agree on costs about what one token used to. It takes the same two forms as the model — a
path, or `hf:owner/repo/file.gguf` — and `--draft auto` finds the one a repository ships
wherever the publisher put it: at the root, under `MTP/`, or in a sibling `-MTP-GGUF`
repository. Beware that a `-MTP-GGUF` repository is not always heads: for
Qwen3.6-35B-A3B it is the whole model rebuilt with the prediction layers in it, 36G of
weights for `--spec draft-mtp`, and `auto` correctly reports no draft rather than
offering it as one. `hub.draft_note(repo)` reads the head's own `MTP/README.md` (or
`README.md`) for the sentence that says why a head needs something more than the model
itself — `poolhouse-models files` prints it under the draft line it already reports, so a
publisher's warning is read before a load, not guessed at after one fails.

**A head that borrows its target's embeddings needs a fork, and one chooser, told which binary will serve, decides.**
A `shared` head carries only the draft block and borrows the trunk's embeddings from the target,
which mainline llama.cpp cannot do (it loads a draft as a whole model). A head that carries its own
loads on mainline. There used to be three
resolvers for `--draft auto`, and the one the bench used chose a borrowing head for mainline twice,
paying an 87G load each time to reach the error. Now there is one:
`hub.choose_head(model, binary=...)` returns what to serve, the `--spec-type` it needs, and
one sentence saying why ("shipped beside the weights", "withheld: this head borrows its
target's embeddings, which only a fork build loads", "no head shipped beside the weights"),
with the build read off the binary itself (`serve.binary.borrows`: a build under
`named/` or whose `BUILD.json` names a fork can borrow; `current`, brew and anything on PATH
cannot). A fork build is given unsloth's recommended `shared-Q8_0` head; mainline avoids a
`shared` head altogether. Which head a build is offered is read off the file's name, never off a
README's prose, which can be older than the files beside it. A mainline server starting with a head
from a Hub cache is handed the newest copy it loads (`serve.drafthead`, `docs/model-discovery.md`,
"New uploads"). The model may be an `hf:` reference, a path (the repository is
read off the Hub cache's directory name), or a bare filename; offline, the head already
beside the weights on disk is the answer. `poolhouse-serve up --draft auto` prints the
reason and the README's sentence under it, and `poolhouse-models files` prints the head,
the warning, and what `this build` and each `--build NAME` on this machine would serve —
which build a head needs, before a load rather than after one fails.

**A named build keeps a fork beside `current` instead of replacing it.**
`poolhouse-serve build --repo OWNER/REPO [--ref TAG|BRANCH|SHA] --name NAME` builds a fork
from source the same way `--from source` builds master; `--from release --tag TAG`
downloads a matching release asset instead — and does not need a compiler, or a compile
that would perturb whatever else is on the GPU or the CPU right now. Either way the result
lands at `~/.poolhouse/llama.cpp/builds/<name>-<commit>/`, verified the same way `current`
is (answers `--help`) — except a named build is not required to be a superset of `current`'s
architectures; a fork may read fewer on purpose, or be younger, and that is reported rather
than refused. `~/.poolhouse/llama.cpp/named/<name>` points at it once verified; `current`
is never touched. Select it with `poolhouse-serve up --build NAME` (which resolves the
binary through the named link), `find_binary(build=NAME)` for a direct library caller, or
`$POOLHOUSE_LLAMA_BUILD=NAME` for one with no `build=` to pass — all three outrank `current`
but never an explicit path or `$LLAMA_CPP_SERVER`. `poolhouse-serve build --list` shows
`current` and every named build with commit, age and repo; `poolhouse-doctor` (or
`poolhouse-setup --checkouts`) lists them too, beside `current`'s own age.

Measured on this machine 2026-09-01, from the newest unsloth release
(`b10715-mix-86bd2d3`, a macOS arm64 asset, `--from release` — no compile):
`poolhouse-serve build --repo unslothai/llama.cpp --from release --tag b10715-mix-86bd2d3
--name unsloth`. `--build unsloth` then preflights Qwen3.8-Flash-Next
(`UD-IQ4_XS`) with `mtp-Qwen3.8-Flash-Next-shared-Q8_0.gguf`, `--spec draft-mtp
--spec-draft-n-max 2` cleanly — architecture, shards and every flag check pass — without
ever serving it. The measurement was run later (see "What has been measured"). Unsloth's own
recommended `--spec-draft-n-max` is 2, other reports found 3 or 6 better depending on platform and
`--spec-draft-p-min` (0.7 is the value used alongside them); `--ctx-checkpoints 0` is
needed for a byte-identical comparison at all, because **greedy output with a head on is
not byte-identical on Metal at n-max ≥ 3** (also seen on HIP) — so a bench comparing heads
on this machine must watch its own F1 for a real quality change, not assume decoding stayed
identical just because sampling is greedy.


### Broker runtime provenance

`poolhouse-serve queue --json` includes a `runtime` object. A newly started broker
records the same object in its private registration and returns it through ping and
status: wire protocol, actual PID and process birth, OS owner, claimed requester,
loaded package location/version, Python interpreter/prefix, source commit and dirty
state when running from that source checkout. Installed or frozen packages without
source receipts report the source commit as unknown. No environment secrets are included.

Clients report older brokers without these fields as `unknown`; they do not infer a
commit from the client's checkout. An explicitly incompatible protocol permits
status inspection and refuses mutations with an owned-broker upgrade instruction.
Upgrade only an owned broker at a quiescent boundary, preserving foreign holders.
A reused PID or a socket reporting another PID does not validate the registration.

### Low-VRAM placement

A mixture-of-experts model reads a small part of itself each token, so a machine whose card
cannot hold the file can still serve it: the tensors every token needs sit in fast memory, the
routed experts the card has no room for sit in RAM, and the n-gram table is mmapped from disk.
`poolhouse-serve plan` reads the GGUF **headers** only (tensor names, shapes, types, offsets;
no weights, no server, no GPU) and prints that placement for any machine:

```
poolhouse-serve plan MODEL --vram 24 --ram 64                  # a card and host RAM
poolhouse-serve plan MODEL --ram 16                            # no card: CPU only, paged from disk
poolhouse-serve plan MODEL --unified 96 --ram-gbps 400         # a Mac: no overrides are set
poolhouse-serve plan MODEL --vram 12 --ram 32 --context 262144 --cache-type-k q8_0 --cache-type-v q4_0
poolhouse-serve up MODEL --plan auto                           # the same, for this machine
```

`--context` defaults to the most this placement holds on the machine, up to the model's trained window (the same search as every
other default, over this placement's own memory model, so experts held in RAM count). `up --plan auto` fits a context left unset
the same way, detects the card and RAM through
`poolhouse.hub.probe.machine_memory`, sets `--on-cpu` / `--n-cpu-moe` / `--cpu-moe` (or
`--n-gpu-layers 0` with no card) to what fits, and prints what it chose. A placement flag given
on the command line (`--on-cpu`, `--cpu-moe`, `--n-cpu-moe`) wins and nothing is set. When
the always-needed tensors and the cache do not fit, it refuses with the exact shortfall.

**What goes where.** Roles come from the tensor names (`poolhouse.serve.placement.part_of`).

| Role | Tensors | Placement |
|---|---|---|
| always needed | attention, Gated DeltaNet (`ssm_*`), indexer, router (`ffn_gate_inp`), shared experts (`*_shexp`), token embedding, output head, norms, hyper-connection (`hc_*`), the per-layer-input (`ple_*`) projections, an MTP head | fast memory, every layer, every token |
| routed experts | `ffn_{gate,up,down}_exps`, the expert count read from the tensor shape | the card takes the most layers that fit (`--n-cpu-moe N` moves the first N layers to RAM; `--cpu-moe` moves all); what RAM cannot hold is paged from disk |
| n-gram table | `per_layer_token_embd` (or any `ngram` / `engram` tensor) | `--override-tensor per_layer_token_embd=CPU`, mmapped from disk, a few rows a token |

Sharded files are planned from every shard and each shard is reported with its roles. In the
ISTA-DASLab Coder release, shard 1 (29.6 GB, the transformer) is the resident one and shard 2
(28.8 GB, the n-gram table) is the disk-served one; in the unsloth builds the table shares a
shard with experts, so the shard is reported as holding the table. A tensor type this build's
table does not know (type 42 in `ffn_down_exps` of the IQ1_M Coder) is sized from the offset
to the next tensor and reported as `unknown type 42`.

**What a token reads** is computed from the header, not assumed: each layer's expert bytes
times `expert_used_count / expert_count`, at the types in the file. For the 512-expert Q4_K
shape (the fixture the tests use) that is 1.327 GB a token (10 experts x 3 x 2560 x 640 x 48
layers at 4.5 bits); for the pruned 256-expert Coder IQ1_M header it is 937 MB; for the
UD-IQ4_XS header on this machine 1.1 GB.

**Caches at 128k** (from the header: `attention.compress_ratios` or `full_attention_interval`
for the layers that hold a cache, `head_count_kv`, `key_length`, `value_length`,
`attention.indexer.key_length`, the `ssm.*` sizes for the recurrent state). For Flash-Next:
12 layers x 2 KV heads x 256 x (K + V) = 24,576 B/token at f16, 13,056 at q8_0, 6,912 at
q4_0, so 3.22 GB / 1.71 GB / 0.91 GB at 131,072 tokens. The sparse-attention indexer keeps a
cache beside the K/V of the same 12 layers: one key head of 128 and its pooled row (256 values,
no V; `llama_memory_hybrid_idx`), 6,144 B/token at f16, 3,264 at q8_0, 0.81 GB / 0.43 GB at
128k, so K/V plus indexer is 4.03 GB at f16 and 2.14 GB at q8_0 (30,720 B/token at f16: from llama.cpp's source, **not measured** on build b13035; the 2026-09-02 measurement was 49,152), plus 112 MB of recurrent state a sequence
(36 layers x (3 x (6144 + 2 x 16 x 128) + 128 x 6144) x 4 B). Quantised K costs more quality
than quantised V, so q8_0 for both is the default and V goes to q4_0 before K does. Compute
buffers are an assumption (`--compute`, default 2 GB with the runtime; the measured Metal
buffers were 0.38 GB at 32k and 0.55 GB at 64k tokens, nothing measured at 128k or on CUDA).

**Machine classes at 128k, q8_0 K and V** (`plan`, 2026-10-10, both models' real headers; the
512-expert model is UD-IQ4_XS because its header is on this machine, Q4_K_XL is 16.5 GB
bigger on disk). Card/RAM columns are the plan's resident bytes in GiB. Every speed is an
**estimate**: decode = 1 / max over tiers of (bytes read per token / bandwidth), with 300 GB/s
card, 50 GB/s RAM, 3 GB/s disk assumed and experts used uniformly; prompt = tokens / max(
bandwidth-bound time, compute-bound time), 512-token micro-batches, 20 TFLOPS assumed. Nothing
here was run.

| Machine | Model | Placement | Card / RAM / disk | Decode (est.) | Prompt (est.) |
|---|---|---|---|---|---|
| 8 GB card, 32 GB RAM | both | refused: short by 1.9 GB (Coder), 2.8 GB (IQ4_XS) | | | |
| 12 GB card, 32 GB RAM | Coder IQ1_M | `--n-cpu-moe 45` | 11.2 / 21.7 / 26.8 | 31-55 tok/s | 1,051 tok/s |
| 12 GB card, 32 GB RAM | UD-IQ4_XS | `--cpu-moe` | 10.3 / 28.0 / 54.3 (27.4 paged) | 4.6-5.2 tok/s | 49 tok/s |
| 16 GB card, 32 GB RAM | Coder IQ1_M | `--n-cpu-moe 37` | 15.3 / 17.5 / 26.8 | 34-68 tok/s | 1,241 tok/s |
| 24 GB card, 64 GB RAM | Coder IQ1_M | `--n-cpu-moe 21` | 23.2 / 9.6 / 26.8 | 42-64 tok/s | 1,506 tok/s |
| 24 GB card, 64 GB RAM | UD-IQ4_XS | `--n-cpu-moe 37` | 23.3 / 42.4 / 26.8 | 29-56 tok/s | 525 tok/s |
| 32 GB card, 64 GB RAM | Coder IQ1_M | `--n-cpu-moe 4` (f16 cache: 10) | 31.0 / 1.8 / 26.8 | 55-60 tok/s | 1,506 tok/s |
| 32 GB card, 64 GB RAM | UD-IQ4_XS | `--n-cpu-moe 30` | 31.4 / 34.3 / 26.8 | 32-59 tok/s | 617 tok/s |
| 12 GB card, 16 GB RAM | Coder IQ1_M | `--n-cpu-moe 45`, 9.7 GB paged | 11.2 / 12.0 / 36.5 | 6.3-7.4 tok/s | 136 tok/s |
| no card, 16 GB RAM | Coder IQ1_M | `--n-gpu-layers 0`, 20.9 GB paged | 0 / 12.0 / 47.7 | 2.7-3.4 tok/s | 67 tok/s |
| Mac, 96 GB usable | Coder IQ1_M | none (unified) | 32.9 resident, 26.8 mmapped | 78 tok/s at 400 GB/s | 1,506 tok/s |
| Mac, 96 GB usable | UD-IQ4_XS | none (unified) | 65.7 resident, 26.8 mmapped | 68 tok/s at 400 GB/s | 1,499 tok/s |
| Mac, 24 GB usable | Coder IQ1_M | none, 8.9 GB paged | 24.0 / 0 / 35.7 | 7.4-8.1 tok/s | 159 tok/s |

Reading the table: a 24 GB card keeps about 14 GB of experts beside the hot path
(4.1 GB), a 3.3 GB cache and 2 GB of buffers; a 32 GB card holds the Coder's 29.6 GB shard with
4 layers of experts in RAM at q8_0 and 10 at f16 (the f16 cache is 6.1 GB, so it does not
fit whole); with 16 GB of RAM the experts RAM cannot hold are read from disk each token and
the speed is the disk's (NVMe-bound: tokens/s = disk GB/s / paged expert bytes read per token).
On a Mac the CPU and GPU halves are one pool, so no override is set and `--on-cpu` buys
nothing; a pool smaller than the experts pages the rest from disk the same way. The decode
ranges are tiers overlapped (upper) to tiers in series (lower). The prompt speed assumes
every expert is read once per micro-batch, ignores the attention score cost and PCIe
transfers of weights computed on the other device, and is the practical cost of a long coding
context: a 128k prompt is 87 s at 1,506 tok/s and 16 min at 136 tok/s. A third-party engine
(Strata) claims about 1.3k tok/s prompt processing at 4k tokens on a 12 GB card; that is its
author's claim, not a measurement here.

**Measured and estimated.** Measured: the tensor names, shapes, types and sizes (the headers),
the llama.cpp cache allocation per token and the recurrent state (`fit` records), the Metal
compute buffers at 32k and 64k. Estimated: every bandwidth, the compute figure, the 2 GB
buffer headroom, uniform expert use, every tokens/s and prompt figure above. Unmeasured and
needing a GPU lease from the owner: a real `--n-cpu-moe` load on a CUDA card, decode and prompt
speed on any machine class above, compute buffers at 128k, the router's expert skew.

#### The n-gram table

`poolhouse-serve status` measures, on a running server whose model's header names such a table, how much of it the server
maps from the file (macOS) and how much of it is in memory now (macOS, and any system with `mincore`), beside the table's
size. What cannot be measured, as on Windows, it says is unmeasured.

A fresh token reads sixteen rows of Flash-Next's 320M-row table (2-gram and 3-gram, eight
heads each), so 4,096 tokens read about 54,000 distinct pages.

**llama.cpp.** The GGUF stores a row as 90 contiguous bytes (IQ4_NL), one read a lookup, and
the operating system's page cache is the row cache: llama.cpp has no row cache of its own and
no flag for either one. The `unsloth` build asks for a micro-batch's rows with
`posix_madvise(WILLNEED)` before computing it. llama.cpp's own source gathers on one thread
(`GGML_OP_GET_ROWS` takes `n_tasks = 1`) and asks through `llama_prefetch` in
`src/llama-mmap.cpp`, which upstream compiles for macOS since `b9f3599fb` (2026-10-13); a Mac
build of an older commit waits for each page in turn. The commit `poolhouse-serve build` is
pinned to (`verified.json`) is past it, and so is the tracked build `b12825-6d8a8886f`, which
imports `madvise`.

What that line is worth, measured 2026-11-27 on a 128 GB Mac: `llama_prefetch` from
`cbe28bb3c` compiled with and without macOS in its condition, each linked into a one-thread
gather with no model and no GPU, on a clone of the table's shard evicted before every run (0%
resident), 4,096 tokens, 7 runs each, alternating, load 39 to 49: 6.47 s median without (5.71
to 12.86), 0.59 s with (0.50 to 1.96), 878 to 879 MB read either way. A served model's prefill
has not been timed both ways.

Measured 2026-11-27 on a 128 GB Mac, `Qwen3.8-Flash-Next-UD-IQ2_XS` served at 262,144 tokens
by `unsloth-b10715-mix-86bd2d3`, 4,096-token prompts of repository text sent to `/completion`
as token ids with `cache_prompt` false, each once and then again:

| rows in the page cache before | pairs | first send | second send (all cached) |
|---|---|---|---|
| 21% to 38% | 6 | 7.85 to 8.36 s, 496 to 695 MB read | 7.48 to 7.68 s, 0 MB |
| 90% | 2 | 7.55 and 7.66 s, 98 and 148 MB read | 7.50 and 7.59 s |

A prefill there is compute-bound: the table adds 0.4 to 0.7 s in 4,096 tokens (5% to 9%) when
most rows are on disk. A further pair, the first after other work had pushed the server's
pages out, read 20 GB (13.2 s against 7.5 s); the table is at most 1.8 GB of that.

The storage cost alone, on a clone of the table's shard (cold: `msync(MS_INVALIDATE)`, 0% of
pages resident by `mincore`), rows of real text computed with the model's hash, gathered as
`get_rows` does; median and range of 7 runs, 4,096 tokens, other work on the machine
(load 10 to 31):

| gather | seconds | MB read |
|---|---|---|
| 1 thread, no read-ahead (llama.cpp's source on macOS) | 7.6 (5.4 to 10.2) | 1,757 |
| 1 thread, `MADV_RANDOM` | 6.6 (4.7 to 10.6) | 878 |
| 1 thread after `madvise(WILLNEED)` of the micro-batch | 0.55 (0.43 to 1.16) | 878 |
| 12 threads, no read-ahead | 0.75 (0.66 to 1.23) | 1,757 |
| table resident | 0.04 (0.03 to 7.0) | 0 |

Reading the whole 28.8 GB table ahead (`warm.prefault_ranges`) takes 9.6 s from cold and
leaves it resident 70 s later. Resident pages are the page cache's to take back: straight
after a sequential read on a busy machine, three of seven runs had lost 2% to 4% of them, and
those gathers took 0.5 to 7 s on one thread. Poolhouse does not read the whole table ahead.

**MLX.** `QuantizedMMapNGramEmbedding` reads a row from three tensors (weights, scales,
biases) with numpy on one thread. Every MLX load gives the table `spec.ple.ReadAhead`, which
faults the wanted rows in on 16 threads before the gather.

A second layout is **opt-in and off by default**: `poolhouse-serve up mlx:MODEL
--ngram-rows` also writes the table as one 100-byte record a row and reads that
(`spec.ple.interleave`).

- Disk: as many bytes again as the table, 32.0 GB for Flash-Next
  (`<cache>/spec/weights/<model>/ple-q4.rows`). The load is refused when the disk lacks that
  and 20 GB over.
- Time: written once, during the first load that asks for it; 68 s from a cold source on the
  128 GB Mac below.
- Once written, every later load of that view reads it, with or without the flag. Deleting
  the view's folder removes it; the next load links the view again from the checkpoint.
- Gain: storage reads only (the table below). **No end-to-end MLX timing exists**, with the
  store or without it.

Measured 2026-11-27 on the same Mac with mlx-vlm's storage class and a table of the real
shape filled with synthetic bytes (the checkpoint's table shards 2 to 6 are not on that
machine, so this times reads and no model), cold, 4,096 tokens, median and range of 5 runs:

| layout | one thread | `MADV_RANDOM` | 16 threads read ahead | resident |
|---|---|---|---|---|
| checkpoint (three reads a row) | 10.3 s (9.5 to 15.1), 4.8 GB | 12.8 s (9.9 to 17.2), 2.4 GB | 1.67 s (1.48 to 2.75) | 0.14 s |
| one record a row | 6.4 s (5.4 to 9.4), 1.8 GB | 6.1 s (4.9 to 9.9), 0.9 GB | 0.61 s (0.51 to 1.03) | 0.12 s |

`cache_rows` (mlx-vlm's in-process row cache) is left at 0. Six consecutive 4,096-token
prompts of repository text on the one-record layout, one thread, medians over the five later
prompts; `lru` is the share of a prompt's rows found in the cache.

| table pages | `cache_rows` | runs | s (range) | MB read | lru | process memory | load |
|---|---|---|---|---|---|---|---|
| cold at the start, then kept | 0 | 3 | 4.4 (2.8 to 5.8) | 1,255 | 0% | 184 MB | 6 to 9 |
| cold at the start, then kept | 65,536 | 2 | 5.2 (3.1 to 8.8) | 1,294 | 10% | 263 MB | 6 to 29 |
| cold at the start, then kept | 1,048,576 | 1 | 8.3 (5.7 to 10.9) | 1,300 | 13% | 340 MB | 21 to 36 |
| dropped before every prompt | 0 | 1 | 8.1 (6.2 to 10.9) | 1,673 | 0% | 169 MB | 30 to 40 |
| dropped before every prompt | 1,048,576 | 1 | 7.7 (4.1 to 7.8) | 1,454 | 13% | 338 MB | 27 to 51 |
| resident | 0 | 1 | 0.12 (0.08 to 0.78) | 4 | 0% | 175 MB | 39 to 41 |
| resident | 65,536 | 1 | 0.10 (0.07 to 0.10) | 0 | 10% | 261 MB | 36 to 39 |
| resident | 1,048,576 | 1 | 0.09 (0.07 to 0.10) | 0 | 13% | 337 MB | 34 |

With the pages kept, the rows the cache holds are rows the page cache holds, and it saves no
disk read. With the pages dropped between prompts it saves the reads of the rows it holds
(13% of rows); the time difference is inside the spread of the runs. Resident, the difference
is within noise. Times under different loads are not comparable; the MB columns are.

#### Warm manifest

The n-gram table and the cold experts are mmapped, so the first tokens after a load wait for
the page cache. `poolhouse-serve warm MODEL --record` asks the OS which pages of every expert
and n-gram tensor are in the page cache now (`mincore` on a read-only mapping; POSIX only) and
merges them into `MODEL.warm.json` beside the first shard; `--prefault` and `up --plan auto`
ask the OS to read those ranges ahead in a background thread
(`madvise(WILLNEED)` on a read-only mapping on Linux and macOS, `PrefetchVirtualMemory`
on Windows, which is written and not run here), so `up` returns without waiting. The manifest
is versioned, carries each shard's size and mtime, and is ignored when any of them changed.
Recorded: per tensor the resident byte ranges (runs closer than 256 KiB joined, at most 20,000
runs), with the shard and layer. That is page-level residency, including whatever read-ahead
pulled in beside a touched page. Planned, not built, because llama.cpp does not report them:
per-expert activation counts per layer and per-row n-gram gather counts, which need the patch
below.

#### Designed, not built: a per-expert hot cache

KTransformers and fiddler keep the experts the router chooses most on the GPU and the rest on
the CPU. llama.cpp's `--n-cpu-moe` places whole layers by index. A patch would count router
outputs per (layer, expert) in the MoE graph, write the counts out, and at load place the
`k` hottest experts of every layer in a per-layer GPU buffer with an indirection table (cold
experts stay on the CPU). It earns its place only if the router is skewed on real prompts: if
10 of 512 experts per layer carry, say, half of the routed tokens, a card holding the hot
20% of experts reads 80% of the expert bytes from fast memory instead of the share
`--n-cpu-moe` gives it. The evidence needed first is the measured activation skew per layer
on real coding prompts (a histogram of router choices, which needs the counting patch run on
a GPU the owner has leased), and the same run with `--n-cpu-moe` for the baseline. Until
that exists, the uniform-use assumption in the estimates is a floor on what a hot cache could
gain, not a measurement.

#### A second engine: Strata

[docs/strata.md](strata.md) covers serving this model with `--engine strata`: what is installed, what it does not do, and
`poolhouse-serve strata-proof`. llama.cpp stays the default until both are measured on the same device.
