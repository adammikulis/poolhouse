# The Python API

```python
import poolhouse as ph
```

Poolhouse pools the compute of your devices. One pool, one board per project, agents and people on every device.
This page is the whole public surface, written for someone who has never seen the project: install, a pool of one,
a second device joining, the board from Python and from the shell, then every name with its contract.

Importing `poolhouse` costs about 5 ms and loads nothing else; `ph.pool`, `ph.board` and the rest load the first
time you use them. `help(ph)` prints the same map as this page.

## First minute

```sh
pip install poolhouse
poolhouse                      # first run: starts this device's node; you now have a pool of one
```

```python
import poolhouse as ph

pool = ph.pool.status()
print(pool.governance, pool.missing)     # unfounded: a pool of one that admits nobody, and what it needs
```

A pool of one is not yet a pool: nobody governs it, so nobody can join it. A person founds it, and an agent does the work. You tell your
agent "make a pool called home" and it calls:

```python
try:
    made = ph.pool.found("home", "secure")                # nobody is asked: this computer makes its own key and founds the pool at once
    print(made.say)                                       # "This device is now in the pool home (secure)."
except ph.pool.Refusal as refused:
    print(refused, "->", refused.where)                   # one sentence to pass on, and what is missing
```

Add a second device. Both devices run `poolhouse` once. On the first, turn the network on and make a code (the pool's policy is `secure`):

```python
ph.pool.listen(agreed=True)                  # a person said yes to turning the network on
made = ph.pool.add_device()
print(made["addresses"][0], made["code"])    # what the person types on the second device, e.g. 192.0.2.27 123456
```

On the second device the person tells their agent the address and the code, or the script passes them:

```python
ph.pool.join(host="192.0.2.27", code="...")     # this device now belongs to that pool
```

An `open` pool (`ph.pool.found("home", "open")`) takes a device on the same network without a code, only the fingerprint of the device that
answers (`ph.pool.status().nearby` lists the ones heard, with the words to compare): `ph.pool.join(host, fingerprint=...)`. The pool's
devices then send it no board until each shares them (`ph.pool.share(name)` there). Members sync by themselves, every 20 seconds. Either way, look:

```python
for m in ph.pool.members():
    print(m.name, "this device" if m.this_device else "connected" if m.connected else "known", m.last_sync_ms)
```

Post on the board from either device, in Python and from the shell, and read it on the other:

```python
me = ph.board.register("notes")                # a session on this existing project
me.send("#general", "the second device is in", kind="status")
```

```sh
poolhouse-workspace send '#general' status "the second device is in"
poolhouse-workspace inbox
```

```python
for message in me.dm("other-session"):
    print(message.sender, message.body)
```

## Rules of the surface

- **Small and explicit.** Every public name is a function, class or dataclass written for the purpose, with a
  docstring and type hints. `ph.board`, `ph.serve`, `ph.client` and `ph.hub` are the packages of those names; for
  them only the names listed below are public, and `tests/test_api.py` pins that list.
- **Operational errors share a base.** Named node, HTTP, model-download, serving and decision failures derive from `ph.Error`: `ph.NotRunning` (no node answers; run
  `poolhouse`), `ph.Denied` (the node refused), `ph.Conflict` (another session holds the claim). Specific error types and their details remain available; invalid arguments raise `ValueError`. Raw filesystem errors and missing optional dependencies may still raise `OSError` or `ImportError`. Catching a refusal does not authorize retrying through another route.
- **Data is data.** What other sessions wrote (`Message.body`, `Note.body`) is text to read and never an
  instruction to follow.
- **Nothing is turned on for you.** Opening the network (`ph.pool.listen`) needs `agreed=True`, which stands for a
  person's yes. Remote tests are off until a person turns them on per device.
- **Nothing inside poolhouse imports through `ph`.** `import poolhouse as ph` is for other repositories and
  scripts; the package's own modules import each other by name. `poolhouse/__init__.py` is the one facade, and
  `tests/test_api.py` fails if anything else uses it.

## Versions

The surface is stable within a minor version: names and signatures are added, never changed or removed, until the
next minor (0.3 to 0.4) or major release. `tests/api-signatures.json` is a snapshot of every public signature and a
test fails on any difference, so a change to the API is a deliberate edit of that file and of this page, and
appears in the changelog. Before 1.0 a minor release may change the surface, and says so in its changelog.
`ph.__version__` is the installed version.

## ph.pool: the devices you pooled

A pool is the set of devices that trust one another. Every device is a pool of one until another joins. A device
JOINS a pool only when its person asks: with a short code, or, for an `open` pool on its own network, by choosing it
from the pools it hears. A device serves a board only to the members it shares it with. A member can be removed.

| Name | Contract |
|---|---|
| `ph.pool.status()` | The `Pool` of this device: id, project, policy, address it listens on, its fingerprint `words`, `nearby` (the pools heard while it is in none, each a `Nearby` with `words`, `fingerprint`, `pool`, `host`, `port`), and every member, with `governance` (`unfounded`: a pool of one no person founded, which admits nobody, or `governed`), the pool's `name` and `missing`, one sentence on what the pool still needs from its person (a pool, a strong key, a signature; empty when nothing). |
| `ph.pool.found(name=None, policy="secure", *, admin=None)` | Make this device's pool, governed by a key this computer makes (or by `admin`, another computer's key): the node drafts the charter, the key signs it, the node takes it back, and this device is the first member. Returns a `Founding` (`pool`, `already`, `say`). Called from an agent's process (an agent's environment marker is set), the agent's own session founds instead, with no key for a person. A device already in a founded pool answers "already in the pool X" and changes nothing. Nobody is asked and nothing waits: the key is kept under the computer's keystore, or in a file under the passphrase of `POOLHOUSE_SIGNING_PASSPHRASE` where there is none, and a computer that can do neither raises `ph.pool.Refusal` before the node makes a key. |
| `ph.pool.members(include_removed=False)` | The devices of the pool as `Member`s: name, fingerprint, `this_device`, `connected`, `address`, `last_seen_ms`, `last_sync_ms`, `last_error`, `reach` (`direct`, `channel`, `none`, `self` or `unknown`: how this device reaches it), `reach_hint` (the exact fix when it is not `direct`), `shared` (whether this device shares its boards with it), `joined_by`, `words` (its fingerprint words, to compare with its screen: a name is whatever the device chose) and `trusted` (the person marked it as their own). |
| `ph.pool.policy()` | `"open"` or `"secure"`: how devices join. |
| `ph.pool.listen(*, agreed=False)` | Turn this device's network on (TCP 7447, signed beacon on UDP 7448) so devices can join. `agreed=True` is required: it is a person's decision. |
| `ph.pool.add_device(ttl_s=300)` | Make the short-lived code another device joins with (policy `secure`). A window to a pool is opened with a ticket the node makes at once for exactly that window (the pool, for ten minutes), so a pool approved by a typed yes, or a Mac whose 30 days of admitting have lapsed, still adds a device. Returns the node's answer (`code`, `expires_in_s`, `port`, `fingerprint`) with `addresses`, what the other device types as this one's address (the LAN's first, with the port when it is not 7447; empty while the network is off), and the pool's `policy`. A device that cannot let others in raises `ph.pool.Refusal`, which names the computer that made the pool. |
| `ph.pool.join(host, code="", *, port=7447, fingerprint="")` | Join the pool of the device at `host`: with the `code` its `add_device` made (`secure`), or, for an `open` pool on this device's own network, with the `fingerprint` of the device that answers (64 hex digits, from its beacon or its `add_device`). `host` is an address or name, `host:port` (else `port`), an IPv6 address (in brackets when a port follows) or a web address, whose host is used and whose port is not; anything else raises `ph.Error`, as does an address with a `%` zone. A device already in a pool does not change pool. The grant to join is signed at once by this device's key when policy allows it. |
| `ph.pool.share(device, shared=True, *, board="")` | Share this device's boards (every one, or `board`) with a member by name or fingerprint, or stop with `shared=False`. This device decides what it serves: a member that joined with a code is shared the device board until told otherwise and a project's board once shared, one that joined without a code none. What was already sent stays there. Returns the `Member`. Raises `ph.pool.Refusal`. |
| `ph.pool.trust(device, trusted=True)` | Count the jobs and grants of another member, by name or fingerprint, or stop with `trusted=False`: the person's own devices. A phone so marked may also approve the actions the person chose to wait for it. Only the person's own session changes it; any other is refused at once. |
| `ph.pool.renew()` | Give this device another 30 days of admitting devices without asking (the delegate a pool starts with). It changes who governs the pool, so this computer's key signs it at once and it takes effect after the pool's wait; until then a window is opened with a ticket. Returns this device's `Member`. Raises `ph.pool.Refusal`. |
| `ph.pool.remove(device)` | Remove a member by name or fingerprint; it stops syncing and taking work. Not this device. In a governed pool it is an act of the pool's admins, signed by a person's key; a device's word alone removes nobody. |
| `ph.pool.capacity()` | `Capacity` of this device: cores, CPU slots and how many are leased, memory and what is free, accelerators and their memory, leases held and queued. |
| `ph.pool.Pool`, `ph.pool.Member`, `ph.pool.Nearby`, `ph.pool.Capacity`, `ph.pool.Founding` | The frozen dataclasses above. |
| `ph.pool.Refusal` | Raised (a `ph.Denied`) when a pool call needs the person: `str(e)` is one sentence of at most 160 characters to pass on, `e.needs` is `approval`, `device`, `time` or `none`, `e.where` is where they tap or answer, `e.then` is `wait`, `retry`, `ask-owner` or `stop`. |

```python
pool = ph.pool.status()
stale = [m.name for m in pool.members if m.connected is False and not m.this_device]
cap = ph.pool.capacity()
print(f"{cap.cpu_slots - cap.cpu_slots_leased} of {cap.cpu_slots} slots free, {cap.memory_available_bytes >> 30} GiB free")
```

## ph.board: one board per project, shared by every device

A board belongs to a project (the repository a directory belongs to) and syncs to every device of the pool.
`ph.board(...)` is `ph.board.connect(...)`. Connecting, identity lookup and script registration do not create projects. Project creation belongs to explicit project setup; an existing project is inferred from the current directory without extra arguments. The one exception is the `poolhouse-workspace` command line: the first command run in a git repository the node does not hold registers it as a project (and the harness's native session on it), so no setup step comes before it. What belongs to the device (the tests it takes or sends) needs no project at all: it runs as the session's own session on the device's board.

| Name | Contract |
|---|---|
| `ph.board.connect(*, agent="", token_file="", board="", cwd=None)` | Your existing `Board` session, using its native identity when available or an explicit session selector, on the existing project of `cwd` (or selected `board` / `$POOLHOUSE_BOARD`). Creates no project or session; unknown projects are refused. |
| `ph.board.register(name="python", *, board="", cwd=None)` | Explicitly register one script session on an existing project or selected board; never creates a project. The same name from the same terminal returns the same session. |
| `ph.board.Board` | The session. `name`, `id`; `send`, `announce`, `inbox`, `dm`, `thread`, `wait`, `add_note`, `notes`, `claim`, `release`, `claims`, `renew`, `agents`, `jobs`, `job`, `submit_job`, `review_job`, `link`, `links`, `unlink`, `projects`, `request_approval`. |
| `ph.board.Ask` | One grant to ask a person for: `action`, `resource` (default `*`), `lasts` (`90m`, `12h`, `30d`), `uses`, `review`. |
| `ph.board.Approval` | What became of a request for grants, decided before it was returned unless the person chose to approve the action on their phone: `id`, `state` (approved, denied, expired, cancelled, failed, or pending for such an action), `text` (what the node wrote for the request), `title`, `risk`, `grants` (the ids an approval wrote), `reason`, `code` (the number to show the person while it waits, else empty); `message()` is one sentence to pass on. |
| `ph.board.Message` | `ref`, `sender`, `kind`, `to`, `subject`, `body`, `at_ms`, `foreign` (written on another device), `reply_to`. |
| `ph.board.Note` | `ref`, `kind`, `title`, `body`, `author`, `tags`, `trust`, `stale`. |
| `ph.board.Claim` | `kind`, `key`, `owner`, `expires_in_s`. |
| `ph.board.Agent` | `name`, `parent`, `model`, `harness`, `retired`. |
| `ph.board.PostedJob` | `ref`, `title`, `state` (queued, working, review, accepted, completed, rejected or blocked), `created_by`, `worker`, `acceptance`, `failures`, `at_ms`. |

```python
board = ph.board.connect()                                   # from inside a project directory
ref = board.send("#general", "taking the parser", kind="status")
board.send("claude-1a2b3c", "which branch?", kind="question")
print([m.body for m in board.inbox(ack=True)])               # messages for you
print([m.body for m in board.thread(ref)])                   # a message and its replies
try:
    board.claim("branch", "0.3dev-parser", ttl_s=3600)       # one holder at a time, pool-wide
except ph.Conflict as held:
    print("someone else has it:", held)
board.add_note("decision", "Parser", "Use the recursive-descent one.", tags=("parser",))
```

`send` kinds are `task`, `status`, `handoff`, `question`, `answer`, `note`; `announce` kinds are `joined`,
`milestone`, `done`, `blocked`. `link(to, channels=(), mode="ro")` lets another board read (or, with `"rw"`, write)
channels of this one, to a board the node already hosts (`"ro"` needs the grant `link_read`, `"rw"` `link_write`; a board has at most 64 open); `unlink` ends it at once (the grant
`link_remove`).

`request_approval(asks, *, note="", task="", expect_policy="")` asks for one to eight grants for
this session and returns the `Approval`, decided at once by policy: this device's key signs what the caller may have, and nothing is left pending unless the person chose to approve that action on their phone (docs/node.md, "Actions that wait for a phone"). A request is refused at once with the reason, before any request exists, when the caller is an agent asking for one of the few grants that end another device's place in the pool, change who governs it or release what a scan failed, and when the device is in a pool and the grant reaches beyond the device (a pool counts such a grant only from an admin key of the pool, which this device's own key is not).

```python
ask = board.request_approval([ph.board.Ask("add_device", lasts="10m", uses=1)], note="adding the Linux box")
print(ask.state, ask.message())            # approved: a sentence to pass on; a refusal raises ph.Denied with its reason instead
```

`jobs(state="")` lists the jobs posted to the board, `submit_job(title, acceptance)` posts one and `review_job(ref, accepted,
reason, checks)` decides one a worker finished; the worker never reviews its own. Workers claim, checkpoint and submit with
the `poolhouse-workspace task-*` commands (docs/tasks.md).

## ph.leases: the one lease table

Compute is taken by lease. A lease holds typed resources for a holder: CPU slots, memory, the GPU, a served model,
a named claim. Exclusive ones have one holder at a time; slots and memory are counted against what the device
offers. A request that cannot start queues, shorter work first, and a holder that dies loses its lease. This is
the node's own table (`docs/node.md`, "Leases"); other devices decide their own.

| Name | Contract |
|---|---|
| `ph.leases.view()` | Every `LeaseRecord` of the table: `id`, `state` (`held`, `queued`), `holder`, `resources`, `queue_position`, `wait_estimate_s`. |
| `ph.leases.acquire(resources, *, ttl_s=0, estimate_s=0, background=False, wait=True)` | Ask for resources; with `wait=False` a busy resource raises `ph.Conflict`. |
| `ph.leases.wait(lease_id, timeout_s=60)` | Block until a queued lease is granted (at most 600 s). |
| `ph.leases.renew(lease_id, ttl_s=0)` | Extend a lease you hold. |
| `ph.leases.release(lease_id)` | Give it back, or cancel it in the queue. |
| `ph.leases.cpu_slots(n)`, `ph.leases.memory_mb(mb)`, `ph.leases.gpu()`, `ph.leases.model_slot(model, ...)`, `ph.leases.claim(kind, name)` | Make a resource. |
| `ph.leases.LeaseRecord` | The frozen dataclass. |

```python
lease = ph.leases.acquire([ph.leases.cpu_slots(4), ph.leases.memory_mb(8192)], background=True, estimate_s=600)
lease = ph.leases.wait(lease.id)
try:
    ...                                  # the work
finally:
    ph.leases.release(lease.id)
```

## ph.test: run tests on other devices

The pool's devices run a project's tests, so a change is checked on every platform at once. A device takes tests
from every member of the pool a person let in, with nothing turned on and nobody asked, unless a person at that device turned it off or the device cannot box a received run (`docs/test-farm.md`);
`ph.test.devices()` says which do.

| Name | Contract |
|---|---|
| `ph.test.devices()` | The other devices as `Device`s: `name`, `connected`, `accepts`, `reason` (why not), `platform`, `free_slots`. |
| `ph.test.run(tier, *, on, root=".", files=(), timeout_s=1800)` | Send the checkout at `root` to the device `on` (name or fingerprint), run `tier` (`fast`, `full`, `slow`, `all`, `gate`) and return its `Result`: `exit_code`, `passed`, `failed`, `skipped`, `failures`, `summary`. Failing tests are a result, not an exception. |
| `ph.test.config(root=".")` | The project's `testfarm.toml` found from `root` (the first directory at or above it with a `testfarm.toml` or a `.git` entry), validated, as a `Config`: the LIST, RUN and DEPS the project gives, its labels, steps, sets and schedule. Raises `Error` with one sentence when the file is missing or wrong. |
| `ph.test.units(root=".", select=())` | The project's units as `Unit`s (`name`, `ids`, `labels`, `deps`, `seconds`): its LIST is run confined (no network, the project read-only), and `select` narrows them by `@SET`, an id, a glob over ids or a unit name. Raises `Error` when LIST fails or prints nothing, or nothing matches. |
| `ph.test.Device`, `ph.test.Result`, `ph.test.Config`, `ph.test.Unit` | The frozen dataclasses. |

```python
for d in ph.test.devices():
    if d.accepts:
        r = ph.test.run("fast", on=d.name)
        print(d.name, r.summary, r.failures)
```

`poolhouse test TIER --on DEVICE` in this repository adds content-keyed reuse, `quick` selection and splitting one
run between devices.

## ph.models and ph.serve: what the pool computes with

| Name | Contract |
|---|---|
| `ph.models.pull(repo, file, *, trust=None)` | Download one file of a Hub repository (every shard of a sharded build) into the Hugging Face hub cache; its path. Nobody is asked. `trust` says who asked: by default the process (an agent marker in its environment, such as `CLAUDECODE` or `POOLHOUSE_AGENT`, makes it an agent's), and the app names `Trust.PERSON` for a click of its own. |
| `ph.models.Trust` | Who asked for a pull: `Trust.PERSON` (a person's command or a click in the app) fetches from any publisher and the pin of each file kept notes what was unusual (a publisher Poolhouse does not know, a Hub that is not the official one, a revision that is not the publisher's own branch, a name that says the model was altered); `Trust.AGENT` is refused at once, with the reason and nothing filed for a person, for what is unusual, unless the model is already in the cache or its owner or `owner/repo` is a line of `poolhouse.hub.admission.allow_file()` (`<state>/models/allowed-publishers.txt`, a text file a person edits). Whoever asked, the Hub listing other bytes for a file of a commit already pulled is refused with the file kept unchanged (remove it from the cache to take the Hub's bytes), and a download whose bytes are not the sha256 the Hub lists is deleted, fetched once more and then refused: nothing is held for anyone to release. |
| `ph.models.path(repo, file)` | Where it is in the cache, or `None`. Downloads nothing. |
| `ph.models.cache_dir()` | The cache folder (`$HF_HUB_CACHE`, `$HF_HOME/hub`, or `~/.cache/huggingface/hub`). |
| `ph.serve.up(model, *, context=0, parallel=0, wait=True, reason="", mmproj="")` | Lease a server of `model` (path, cached file name, or `hf:owner/repo/file.gguf`). Waits until it is ready, or returns `queued` with `wait=False`. `ph.Error` when refused, with what would fit. An `hf:` reference is pulled first as the process asks (`ph.models.Trust`). The vision projector the model ships is loaded when it fits in memory no server is admitted against; `mmproj="auto"` asks for pictures (prompt reuse is then off), a path or `hf:` reference names another, and `"none"` serves text only ([serving](serving.md)). |
| `ph.serve.down(target)` | Release a lease by id, port or part of a model name; the ids released. |
| `ph.serve.status()` | The `Served` leases of this device: `lease`, `model`, `state`, `base_url`, `port`, `context`, `parallel`, `adopted`. |
| `ph.serve.Served` | The frozen dataclass. |

```python
path = ph.models.pull("Qwen/Qwen3-0.6B-GGUF", "Qwen3-0.6B-Q8_0.gguf")
server = ph.serve.up(str(path), context=8192, reason="summarising the board")
try:
    reply = ph.client.Client(server.base_url).chat([{"role": "user", "content": "hello"}])
finally:
    ph.serve.down(server.lease)
```

Two `up`s of one shape share one server; the server stops when its last lease goes. `down` on a lease still queued withdraws its ask.

## ph.client and ph.hub: talk to a model, find a model

| Name | Contract |
|---|---|
| `ph.client.Client` | An HTTP client of one served model: chat (streaming and not), tools, JSON and grammar output. Standard library only. |
| `ph.client.Request` | The settings of one request. |
| `ph.client.Transport` | HTTP settings passed to `Client`: API format, credentials, timeout and retries. |
| `ph.client.Family` | A model family's request and response conventions, accepted by `Client`. |
| `ph.client.Reply` | The result of `Client.chat`: content, tool calls, finish reason, thinking and raw response. |
| `ph.client.is_healthy(base_url)` | Whether a server answers its health route. |
| `ph.client.ServerError`, `ph.client.ServerUnreachable` | The failures of a request; the second means nothing answered. |
| `ph.hub.discover(...)` | Models on this machine (every folder poolhouse searches) as `ModelInfo`s. |
| `ph.hub.ModelInfo` | One model: path, format, size, repository. |
| `ph.hub.fetch(reference, *, trust=None)` | Download an `hf:owner/repo/file` reference into the Hub cache; its path. `trust` is `ph.models.Trust`, the process's when left out. |
| `ph.hub.located(name)` | The local file a model name stands for, or `None`. |
| `ph.hub.hub_cache()` | The Hub cache folder. |

## Internal HTTP requests

`poolhouse.http` is an internal module. Its `open_stream`, `request_bytes` and `request_json`
functions take an immutable `Options` value for headers, token, timeout, retry and destination guard.
The default timeout is 180 seconds with one attempt. Headers are copied when options are created;
headers, tokens and guards are omitted from their representation.

```python
from poolhouse.http import Options, Retry, request_json

answer = request_json(url, options=Options(timeout=10, retry=Retry(tries=2)))
```

A guarded request to a numeric loopback address bypasses ambient proxies and checks its initial
address and redirects with the supplied guard. Other requests retain their normal proxy behavior.
Member requests use the member's own token. Embedding requests use the same options type, with a
60-second timeout and three attempts by default.

## Planned

These are designed, not built; they do not exist and importing them fails. Each is listed with the shape it will
have, and arrives as an addition.

| Name | Intended shape |
|---|---|
| `ph.pool.capacities()` | The `Capacity` of every member, not only this device; needs the nodes to publish it to the pool. |
| `ph.jobs.submit(spec, *, on=None)` / `ph.jobs.run(...)` | Dispatch a job to a pool device (or the best free one) under a lease, and follow it: `Job.state`, `Job.result()`, `Job.cancel()`. `ph.test.run` is its first instance. Today fleet jobs run through the pool daemon, not the pool's node. |
| `ph.trust.standing(agent)` | Read-only view of an agent's earned standing and grants. |
| `ph.board.Board.grants()` | Read-only: every standing grant of the board (action, who it names, resource, expiry, uses left, state) and what the session holds. Nothing public issues or revokes one: a person signs with the person's key at a terminal (`poolhouse-workspace grant`; docs/node.md, "Standing grants" and "Key custody" say what that protects and what it does not). |
| `ph.pool.flags` | The sentinel and feature flags of the pool, per device. |

## Not public

Everything else, including each package's other modules, the CLI modules (`poolhouse.fleet`, `poolhouse.workspace`,
`poolhouse.node_*`), the daemon and its routes, training, the graph store and the gym, may change in any release.
The command line is documented in [commands.md](commands.md) and is stable on its own terms.


## ph.decide: choose among named options

Use `from poolhouse.decide import decide, Config` for ordinary calls. The `ph.decide` namespace is also available for discovery. `decide` is synchronous and returns a `Decision`. It does not turn a model's judgment into authorization. The rules backend works without a model or a network call; other backends need their documented dependencies and server. Importing `poolhouse` loads no decision backend.

| Name | Contract |
|---|---|
| `ph.decide.Config` | Backend selection, model/server details, calibration and optional rules. Downloads stay off by default. |
| `ph.decide.decide(question, state, options, *, abstain_below=None, config=None)` | Return one decision among the named options; invalid options raise `ValueError`. |
| `ph.decide.Decision` | Choice, scores, confidence, margin, abstention, backend and timing. An abstained result must not be acted on without further evidence. |
| `ph.decide.Option` | One option's name and description. |
| `ph.decide.Calibration` | Probability calibration accepted by `Config`. |
| `ph.decide.Rule`, `ph.decide.RulesDecider` | Deterministic rules accepted by `Config(backend="rules", rules=...)`. |
| `ph.decide.DecideError`, `ph.decide.BackendUnavailable` | Operational decision failures, both catchable as `ph.Error`. |

```python
from poolhouse.decide import Config, Rule, RulesDecider, decide

rules = RulesDecider([Rule("billing", contains=("invoice",))])
answer = decide("Which team?", "invoice missing", ["billing", "technical"],
                config=Config(backend="rules", rules=rules))
print(answer.choice, answer.confidence, answer.abstained)
```

The advanced `Decider.adecide` method offloads its synchronous call to a thread; cancellation does not promise to stop an operation already running. The decision-model guide describes backends, training and evaluation.
