# Security

What Poolhouse trusts, what it exposes, and what each kind of attacker can do. Reviewed
2026-10-02 on `agent/hardening` and carried onto the integration branch; the fix for each
finding is the commit named in the table. Other documents: `docs/credentials.md` (tokens and
keys), `docs/fleet.md` (the daemon), `docs/serving.md` and `docs/serve-admission.md` (model
servers and the broker), `docs/guardrails.md` and `docs/taint.md` (the agent's rails),
`docs/sentinel.md` (what watches for all of it), `docs/assistant-security.md` (the design contract
for anything that acts for a person, with what is built and what is not).

## The model

**Trusted.** The account that runs Poolhouse, the files under `POOLHOUSE_HOME` and
`POOLHOUSE_CACHE`, every device the node lists as a member of the pool, `huggingface.co`, `github.com`
and the Python packages the user installed.

**Not trusted.** Anything that arrives over a network from a name or address the user did not
choose to trust: a web page, a model repository's file list, a downloaded archive, a
redirect, a GGUF file, a machine the pool does not list, and anybody
else on the LAN.

**A pool member is fully trusted.** The daemon runs the command line a device sends it
(`POST /jobs`), downloads what a device names (`POST /models/get`) and writes files a device
sends (`PUT /files/*`). A request from another machine
is answered only over mutual TLS 1.3 by a device whose own certificate the node lists as a member
(`docs/node.md, "Pool compute service bindings"`), so a device is put out alone (`poolhouse pool remove`) and is refused
from its next handshake and next request. A member a person let in runs the test shards (a tree of code and test files) that any other such member sends it, with
no approval, in a fence that keeps the run from this device's keys and credentials where the platform has one (macOS only: other
platforms take no test run); a person runs `python -m poolhouse.testfarm.consent off` to opt a device out. A device that joined
under policy `open` and a removed member get none (docs/test-farm.md).
A job a device submits is limited to an allowlist of Poolhouse commands
(`docs/fleet.md`).
## What listens

| Surface | Default | Who can reach it |
|---|---|---|
| Fleet daemon, TCP 8770 | `127.0.0.1` (plain HTTP); while the machine is in a pool also its network address, for member certificates only; `--lan`, `--host`, `--setup-from-lan` change it; beyond this machine it speaks TLS only | a LAN device that pins its certificate and shows a member device's certificate in the TLS 1.3 handshake, and that the node authorizes for its pool; plain HTTP from another machine is dropped |
| Daemon web interface, `/ui` | this machine alone | other machines only with `--ui-from-lan`, and then over TLS only (it signs in with a launch ticket from the Poolhouse window) |
| llama-server and other model servers | `127.0.0.1`, a random port | this machine; the daemon's `/infer` passes signed requests on to a fixed set of model-server paths |
| `poolhouse graph` page | `127.0.0.1` | this machine |
| Pool node, TCP 7447 listener and UDP 7448 beacon (`docs/node.md`) | on while the node runs | pool members over pinned TLS; the beacon is heard on the LAN segment |
| Bootstrap offer, an HTTPS port chosen at the time | off; only while `poolhouse pool bootstrap` runs, for ten minutes | whoever has the unguessable address; program files only |

## Who can do what

**Somebody on the LAN who is not a member.** Can see that a daemon is there. Until the node authorizes it, this device cannot
run a job, read or write a file, learn the name or device report from `/health`, or open the
web interface. Can send requests; one that is not correctly signed is refused, and an address
with ten failures in a minute is locked out for a minute. Cannot read traffic between devices:
connections are TLS 1.3 at the least to a pinned certificate. Nothing turns TLS off, so file transfers and the streamed
output of the model proxy are protected by the transport alone.

**A web page in the user's browser.** Cannot read the daemon: it listens on loopback, an API
request must be signed with a secret the page does not have, and `/ui` requires a custom header
that a cross-origin form cannot set. A page using DNS rebinding reaches loopback under its own
hostname: unsigned `/health` detail and the web interface setup guard check that the request
names an address, not a DNS name.

**A malicious model file or repository.** A repository's file names are only written under
`POOLHOUSE_HOME` after `safenames.safe_filename`; a download from a URL cannot reach a private or
metadata address at any redirect; a GGUF is parsed by llama.cpp, which is outside this library, and by a reader here that refuses a header that claims more than the file holds.
No model is loaded with a pickle (`torch.load`, `pickle`, `yaml.load` and `eval` are not used on
a file anywhere in the package), and `trust_remote_code` is never set.

**A malicious page being scraped or read.** `poolhouse.web.read` goes through `poolhouse.net`:
the address is resolved once and connected to, every redirect is re-checked, the body is
capped, hidden text and invisible characters are removed, and the result is fenced and marked
untrusted. A URL that only fetched content mentioned is not fetched by itself. The browser
checks every request it makes and downloads nothing. The remaining gap is a name that changes
answer between the browser's check and its load (`docs/internet.md`).

**A malicious release asset or archive.** Names are checked, links and devices refused,
entry count and unpacked size capped, and a release asset must carry a sha256 digest that
matches. The digest proves the bytes are what GitHub holds, not who built them.

## Default-on protections

These apply to every consumer of the library without a switch.

- A model server is started, reused and talked to through the machine's broker and nothing
  else (every lease is the broker's; `tests/test_serve_no_bypass.py` reads the
  source for any other way a process, a connection or the broker's launcher is reached). The broker
  admits a server only when the machine has the memory for it and queues generation requests
  one at a time per pool.
- An `Agent` runs with the built-in rails (tool policy, secrets, untrusted-text fencing, taint)
  and the model tier unless the caller passes `interventions=guard.off(because=...)`, which is
  logged. An empty list is refused.
- A GGUF or safetensors header is read by one bounded reader (`poolhouse.hub.modelfile`): every
  count and length is checked against the file's size, and a header is held to a key-value entry cap, an
  item budget, a nesting depth, a dimension cap and a time budget.
- A server a `ServerManager` starts stops with the process that started it, including when that
  process is killed outright (`stop_on_exit`, a watchdog process, an orphan sweep on the next
  lease that stops only a server whose record proves its pid).
- Importing `poolhouse` registers no signal handler or exit hook, builds no manager, opens no
  socket and writes no file; `poolhouse.__version__` and a `NullHandler` are all it adds.
- The daemon listens on this machine until the machine joins a pool; beyond this machine it
  is TLS 1.3 to a pinned certificate or nothing (there is no switch that turns it off, and a
  listener beyond this machine cannot be built without a TLS context); request framing,
  connection count and time are bounded.
- `poolhouse.http.open_stream` and `build_request` open only `http` and `https`; messages about
  a URL carry no user, password or secret query parameter.
- Everything fetched from the internet goes through `poolhouse.net` (`docs/internet.md`): a
  host allow-list with recorded approvals; loopback, private, link-local, metadata,
  carrier-grade-NAT and multicast addresses refused at every redirect (an operator names an
  exception in `POOLHOUSE_FETCH_ALLOW_HOSTS`); no downgrade from HTTPS; size and time caps;
  a pinned SHA-256 where a manifest lists one, and none to download without one where a digest
  is required; staging in a private directory; GGUF, safetensors, PDF and archive checks;
  a virus scan where a scanner exists; provenance beside the file; a file that fails goes to
  sentinel's quarantine. `tests/test_net_no_bypass.py` fails when another module reaches out.
- llama-server is never handed an `hf:` reference, so it never downloads anything itself.
- Archives unpack through `safenames.unpack`; a remote file name goes through
  `safenames.safe_filename`.
- Child processes (model servers, a device's job) do not inherit tokens and keys.
- An MCP server started over stdio runs under the sandbox (`poolhouse.sandbox`): it reads the
  interpreter and the project, writes a scratch directory, reaches loopback only and sees only
  the environment it was given. With no sandbox available it is not started unless the caller
  passes `AllowUnsandboxed(reason)`, which is logged and sent to the sentinel.
- A credential is read through `poolhouse.credentials`, from a file only its owner can read.
- State, token and credential files are written atomically with mode `0600`.
- Server logs are bounded in count, size and age.
- Decision models are the guard/decider layer, and their kind is a label, not a trust grant:
  `decision` in a listing (`hub.KINDS`) comes from the decider registry or from the words in a
  model's own name, so a file can claim it. The label changes no admission: such a model is
  still served only through a Broker lease, fitted against memory like any other, and the
  hashes in its decider config are checked when it loads.

## The OS keystore

One module, `poolhouse/keystore.py`, talks to the operating system's keystore, and
`tests/test_keystore_gate.py` fails if another does. It holds one master key per user; the
memory vault, the fleet signing key and wrapped credentials use subkeys cut from it with a
purpose label that is also authenticated data. It asks the OS lazily and at most once per
process, stops for good in a process after a refusal (and for ten minutes across processes),
allows twenty operations per hour, lets one process of several that start together do the
asking, and refuses a background process until a person runs `poolhouse security unlock`.
Every operation is a sentinel event without a value. The design and the limits are in
`docs/keystore.md`; the attacks it is tested against are in `tests/test_redteam_keystore.py`.

## What is exempt from the net scan

`tests/test_net_no_bypass.py` fails for any module outside `poolhouse.net` that imports a network
library, opens a socket, runs `git`, `curl` or `pip install` against a remote, or calls
`poolhouse.http`'s request functions. The list of modules it lets through is short and each entry
carries its reason in the test. Three kinds, none of which can fetch from a public host on its
own:

- **The guard's judge model** is attacked directly and measured with a real model: results in
  `docs/redteam/findings.md` ("Judge hardening") and `docs/guardrails.md` ("Attacks on the judge itself").
- **Model servers a person pointed at.** `client/`, `bench/`, `fleet/*` devices, `serve/*` (a
  server's slots and props by local port), and the decide backend (`decide/logprob.py`,
  `decide/router.py`, the server in `POOLHOUSE_DECIDE_URL`, 127.0.0.1:8080 unless set). These
  talk to an inference server the person configured; nothing they get back is installed or kept.
  The decide backend is stricter than `client/`: its URL must be on this machine (127.0.0.1,
  `localhost`, `::1`) unless the operator names the host in `POOLHOUSE_FETCH_ALLOW_HOSTS`,
  because a decider sees every tool call it judges (`decide.logprob.require_decider_host`;
  `tests/test_decide_hosts.py`). `client/` may still name a remote host; that is the person's choice.
- **LAN onboarding** (`fleet/onboard/transfer.py`). A device's
  certificate is pinned and never looked up in a trust store, so this cannot use the pipeline's
  client. What keeps them off the internet is `fleet/onboard/lan.py`: every connection first
  refuses an address that is public (loopback, private, link-local and carrier-grade NAT pass).
  A `DeviceSource` needs a pinned TLS context, or `http` to this machine only. A test removes the
  check and watches it fail, and another asserts the module builds no default-trust client.
- **Tailscale** (`fleet/tailnet.py`, `fleet/onboard/routes.py`). Detection runs only
  `tailscale status --json` (bounded output and time, scrubbed environment, tailnet-range
  addresses only, no auth field copied). `routes.py` checks a member's pinned certificate
  over its LAN or tailnet address after `lan.py` has refused public addresses; a tailnet address
  is a route, not a trust grant, and is learned only from a status device
  whose certificate matched, never from an announcement. See `docs/onboarding.md`.
- **Guest access** (`guest/joining.py`, `guest/local.py`, `guest/gateway.py`). Joining and a guest's calls go to one IP
  address that `guest/wire.private_address` accepts (loopback, private, link-local or a tailnet's; a name, "every address" and a
  public address are refused), and only the certificate pinned at joining is accepted (`joining` holds it to the code's fingerprint
  before anything is sent). The gateway reaches only the guest's own model server that this machine leased, at the address the lease returned.
- **The red-team lab** (`redteam/tools.py`, `redteam/scenarios/fleet.py`,
  `redteam/scenarios/isolation.py`), which only connects to servers it started on 127.0.0.1.

One entry does reach public hosts: the guarded browser's proxy (`scrape/browserguard.py`). It
holds the pipeline's own address rule (`httpguard.resolve`) on every connection of a browser a
model drives, loopback included, and connects to the address it checked.

A relative import such as `from .requests import ...` is a sibling module, not the `requests`
library, and is not flagged. Everything that does reach a public host (the Hub, GitHub, the
geocoder, pages, `huggingface_hub`) goes through `poolhouse.net`: the decider checkpoint and the
injection classifier now do too.

## Internet pipeline

`docs/internet.md` lists every path, what protected it, what protects it now and what is
left. Open in that table: `ddgs` makes its own requests; pip installs unpinned dependencies;
`lm-eval` fetches datasets; a name that changes answer between the browser's check and its
load; a well-formed model with poisoned weights or malware no signature knows passes a scan.

## Findings

Severity is what an attacker gets on the code as it stood at `agent/audit`. File and line are
at that commit.

| # | Sev. | Where | What an attacker does | Fixed in |
|---|---|---|---|---|
| 1 | High | `fleet/daemon.py:396`, `fleet/api.py:99` | A host on the LAN sniffs the static bearer token from plaintext HTTP and has code execution on every device (`POST /jobs`) | `188ff67` signed requests: the secret is never sent, requests are fresh and single-use |
| 2 | High | `fleet/daemon.py:396` | The daemon listened on every interface by default, so a machine that never joined a pool was reachable | `188ff67` loopback unless joined, `--lan`, `--host` or `--setup-from-lan` |
| 3 | High | `fleet/models.py:252`, `fleet/api.py:421` | A device (or anything holding the token) names `http://169.254.169.254/...` or an internal URL as a model source and the daemon fetches it; redirects were not re-checked | `e12a6d2` downloads go through `httpguard`; `db89b03` the guarded fetch itself |
| 4 | High | `fleet/api.py:187,383,542` | `Content-Length` was read with a bare `int()`: a non-number raised in the handler, a negative one made `rfile.read(-1)` wait for EOF holding a thread, a huge one was read into memory | `188ff67` one validated reader, 413 above the cap |
| 5 | Medium | `fleet/api.py:546` | `Content-Range` parsed with a bare `int()`; offsets and lengths were never checked against each other | `188ff67` |
| 6 | Medium | `fleet/api.py` (server) | A client that dripped headers, or opened connections without limit, held a thread each (slowloris) | `188ff67` 15 s header deadline, 30 s socket timeout, 64 connections |
| 7 | Medium | `fleet/api.py:174` | The `/infer` proxy forwarded any path to the model server, including `POST /slots/N?action=erase` and `/props` | `22b0267` allow-listed paths; caches and properties are read-only |
| 8 | Medium | `fleet/api.py` (`/health`) | An unauthenticated caller read the machine name, device report and what it serves | `188ff67` |
| 9 | Medium | `fleet/ui.py` login | Another machine on the LAN opening the web interface sent the sign-in secret over plain HTTP | `0828ee2` `--ui-from-lan` is the named opt-in; now it answers other machines over TLS only |
| 11 | Medium | `serve/manager.py` | A killed host left its llama-server holding GPU memory until the next lease on that port | `c367a8a` exit hook, signal chain and watchdog; `6f93a5a` verified orphan sweep |
| 12 | Medium | `serve/process.py:126,157` | Without psutil, `kill_process_tree` silently did nothing and records were dropped | `c157987` psutil is a core dependency |
| 13 | Medium | `fleet/updates.py:186` | A release asset's name from the API JSON was joined onto a directory (`../`), and an asset with no digest was accepted | `e12a6d2` |
| 14 | Medium | `fleet/updates.py:526` | A tracked repository or branch beginning with `-` or using the `ext::` transport reached `git` as an option or a program | `e12a6d2` validated, and passed after `--` |
| 15 | Medium | `serve/build_release.py:86`, `fleet/llama.py:136`, `fleet/updates.py:238` | Three archive extractors with no size or entry cap; a zip bomb filled the disk | `e12a6d2`, `982b8eb` one extractor, `safenames.unpack` |
| 16 | Medium | `fleet/autostart.py:140,187` | The boot job was staged in a user-writable directory and copied by the privileged command; a user-level process swapped it while the password dialog was open | `70a13f1` the command carries the text |
| 17 | Medium | `packaging/install.sh:112`, `install.ps1:129` | The installers ran what a release zip contained with no integrity check | `60df6a0` digest required and compared |
| 18 | Medium | `serve/binary.py:234`, `fleet/jobs.py:255`, `serve/python_engines.py:56` | A model server or a device's job inherited `HF_TOKEN`, `ANTHROPIC_API_KEY` and every other secret in the environment | `0bc5597` |
| 19 | Low | `sources/html.py:239` | A document with a DOCTYPE and nested entities expanded without bound (`S314`) | `982b8eb` refused |
| 20 | Low | `fleet/autostart.py:109`, `scrape/browser.py:74` | A path or an application name containing `"` ended an AppleScript string | `70a13f1` escaped |
| 21 | Low | `http.py:130,140` | A URL with a password or `?token=` appeared in `ServerError` messages and so in logs; `file:` and `ftp:` were opened by `urllib` | `f36831e` |
| 22 | Low | `fleet/daemon.py:62` | The token file was written with the umask's mode and `chmod`ed afterwards | `188ff67` atomic `0600` |
| 23 | Low | `serve/backend.py:42` | One log per start accumulated forever | `086442d` |
| 24 | Low | `.github/workflows/*.yml` | Third-party actions pinned by tag, no `permissions:` on `ci.yml` and `release.yml` | `2478cfc` |
| 25 | Info | `credentials` (new) | Tokens were read ad hoc from the environment by each caller | `816f978` one resolver; `docs/credentials.md` |
| 26 | Info | `http.check` | The address check ran before the connection, so DNS could answer differently the second time | `db89b03` `httpguard.fetch` connects to the address it checked |
| 27 | Low | `serve/preflight.py:87`, `serve/mlx_tree.py:92` | A model file whose header declares a string, an array or a key-value count of 2^40 made the preflight allocate or loop on it | `35846af` |
| 28 | Medium | `fleet/daemon.py`, `fleet/api.py` | Anyone on the segment read and altered device-to-device bodies (jobs, files, replies) | `d6ea366` |
| 30 | Medium | `hub/header.py`, `hub/cards.py`, `serve/tensors.py` | Three more GGUF readers walked the counts and lengths a file claimed: a 2^60-byte string raised `MemoryError`, a 2^50-item or deeply nested array looped for as long as it liked, and a model list hung on one hostile file | integration: one reader, `hub/modelfile.py` |

`ruff --select S` (bandit) over `src`: 84 findings at `agent/audit`; the `ruff-security` budget
now stands lower by the sites fixed (S104, S202, S314, S310, S107, the sampling `S311`s) and the
rest are the `except ...: pass` sites listed in `HANDOFF.md`. `pip-audit` over the core
dependencies and the `store`, `hub`, `web`, `plot`, `graph`, `scrape`, `vision`, `pdf`, `gguf`,
`train`, `test`, `mcp`, `claude` and `privacy` extras, resolved on 2026-10-02, reports no known
vulnerabilities. There is no lockfile to audit, and `metal-smi` has no Linux distribution to
resolve.

### Supply chain gates

`audit.yml` fails on a known vulnerability in the Python extras (pip-audit), `app/package-lock.json` (npm audit) and
`app/Cargo.lock` (cargo audit), through `scripts/audit_gate.py` and the expiring allow-list
`.github/pip-audit-allow.json`; nothing in the workflow is `continue-on-error`, a report the tool did not produce fails
the job, and `tests/test_supply_chain_audit.py` parses the workflow YAML and runs the gate on recorded reports of all
three formats. `release.yml` builds `sbom.cdx.json` (CycloneDX 1.5, `scripts/sbom.py`, offline: the installed extras and the
`Cargo.lock` crates with their registry checksums) and attaches it to the release. Actions in both workflows are pinned to a
commit. Not covered: npm packages are not in the SBOM, and the audits need the advisory databases, so they run on the
runner, not here.

## Reviewed and clean

- Deserialization: no `pickle`, `marshal`, `yaml.load`, `torch.load`, `eval` or `exec` of data
  anywhere in `src`; weights are read as safetensors or GGUF; `from_pretrained` never sets
  `trust_remote_code`; `np.load` is called without `allow_pickle`.
- Shelling out: no `shell=True`. `poolhouse setup` and `poolhouse doctor` show a fix and run none; every
  process is started from an argument list, and llama-server's arguments are built as a
  list from validated values.
- `fleet/files.py:safe_relpath` refuses absolute paths, `..`, odd characters and escapes after
  `resolve()`; tar extraction was already filtered.
- Constant-time comparison is used for every secret compare (`hmac.compare_digest`).
- Workflows: no `pull_request_target`; the one expression put in a `run:` is a commit SHA;
  `workflow_dispatch` inputs go through `env:`.

## Adding a device (`docs/onboarding.md`)

A device joins the pool with a short join code the node issues to a member (`docs/fleet.md`, "Joining a
pool"); a pool member is fully trusted. Files from devices are checked
against a manifest signed with the controller's Ed25519 key (kept in the
OS keystore; export, rotation and revocation need a person at a
terminal; manifests last three days), chunk by chunk, and are staged for the scan rather than
installed. A gated model goes only to the devices the owner marked as theirs, after their licence
acceptance is on record; credentials never travel. Nothing pushes software to a machine that has none: the owner
opens an offer on it and runs a short, pinned installer, or starts `bootstrap --ssh` with their own
keys, a host key typed in full and a fixed script. Devices are reached only on private, loopback,
link-local or tailnet addresses over pinned TLS; the serving device applies the sharing level and
withholds a quarantined copy; a device whose bytes fail a digest is dropped and reported to
sentinel. `fleet share --models` serves only paths that
resolve inside the model roots at every request, never a quarantined copy, and a gated model only
to the owner's marked devices with the licence acceptance on record, which the downloading device
writes down (who, when, hash) in an append-only file. Routes to a member (this network,
then its tailnet address) always end in the pinned certificate after the public-address check. What this does not cover:
per-device credentials and SSH push to Windows are designed and not built.

## Open

These need a decision, or work that belongs to another branch (`HANDOFF.md`, Poolhouse issue
#18).

- **Windows:** the mode and ownership checks on credential files do not apply, `icacls` is
  best effort, and the exit watchdog was not run on Windows.
- **`scripts/test-on-linux`** needs Docker's daemon; `docs/notes/INTEGRATION-REPORT.md` says whether it
  ran for that integration.

## Sentinel

`poolhouse.sentinel` watches for the attacks above and holds what they touched; the design,
the measurements and the limits are in `docs/sentinel.md`. What it adds to this model, and
no more than what its tests show:

- **A pinned model, binary, adapter or config file that changes is found** at load and on a
  timer, by digest (and by link target), and in the default `guarded` mode moved aside into a
  `.poolhouse-quarantine` directory under the managed root it sits in. Nothing outside
  `POOLHOUSE_HOME`, `POOLHOUSE_CACHE` and the Hugging Face hub cache is ever moved. Release
  moves the file back byte for byte; only a person's confirmed purge deletes.
- **A device that replays signed requests or sends forged ones is refused** once it crosses a
  threshold, through a wrapper around `macauth.Authenticator.check` that the fleet daemon
  installs (`tests/test_sentinel_wiring_serve.py` sends forged requests to a real handler).
- **Text a guard rail denies or reads as an instruction is held**, not shown again, and a
  summary that repeats a held sentence is held too. Nothing a model could be shown comes back
  except through a person's release at a terminal. Rewording defeats the summary check.
- **Release is human-only, and `poolhouse security review` keeps it that way while making it
  easy.** A release or purge needs a grant that only `human.mint` or `human.mint_pressed` can
  make, and both refuse before reading a key unless stdin and stdout are terminals and no
  agent marker (`CLAUDECODE`, `POOLHOUSE_AGENT`, `POOLHOUSE_NONINTERACTIVE`) is set. The review
  screen lowers the cost (one confirming key to release, after showing what is unblocked)
  but not the bar: a purge still needs the id typed in full, the keys come only from the
  terminal, and everything printed from a held subject is escaped and bounded. Viewing
  (`review --list`, `status`) is open to agents.
- **No release takes a click, a terminal or a person.** A quarantine ends by a fixed policy (`Sentinel.resolve_holds`, docs/sentinel.md): when the
  file at its own path verifies against its pin again the hold is released and the moved-aside copy deleted, and a hold lapses by itself
  (a week for a changed file, an hour for any other subject). There is no dialog, no request and nothing for a held text or an agent to press.
  A prompt-injected agent cannot end a hold sooner: `quarantine release` and `purge` are refused to an agent at once with the reason
  (`AGENT_REFUSED`), and ending a hold lets nothing unverified run because a load still checks the file against its pin.
- **Decoy credentials** planted in the state root on the first run of an agent or a daemon turn
  any read or send of them into a high-confidence event that freezes the session.
- **A bare `Agent` is screened without anyone calling sentinel:** a tool call a rail refuses
  is parked and counted, one that names a decoy or a sentinel path is refused, and a result
  that is held or carries a decoy value is replaced. Running without it takes
  `unwatched(because=...)` or `guard.off(because=...)` and is logged.
- **A server is started only for a model that matches its pin** (a model Poolhouse pulled is pinned
  at pull time, `source=pull`; a model it did not pull is pinned on first use and logged as such; a signed
  owner manifest that this machine accepted and that names the file must agree with it, else the file is
  quarantined and an older manifest is refused), and a held model or server cannot be leased or restarted until a person
  releases it. The Broker and fleet daemons scan every pin on a timer
  (`POOLHOUSE_SENTINEL_SCAN`), and `poolhouse security status` says whether that loop is armed.
  Switching sentinel (`POOLHOUSE_SENTINEL=off`) or the scan off needs a reason in
  `POOLHOUSE_SENTINEL_BECAUSE` / `POOLHOUSE_SENTINEL_SCAN_BECAUSE`; without one the switch is
  ignored and logged. A start skips re-hashing a model whose size, mtime and inode are
  unchanged since its last full check; an in-place edit that restores them waits for the scan loop's turn to hash that file (a few gigabytes of the longest unverified files each round) or for a deep scan.
  `docs/sentinel.md`, "What is armed by default", lists what is not wired.
- **Repeated small signals add up.** Guard denials of a running agent, sandbox refusals during
  its tool calls, refused leases and resource-limit hits of a Broker caller are scored per
  session or caller: watch at 3, quarantine (a frozen session, a blocked caller) at 10 within
  ten minutes, released only by a person. Another session or caller is unaffected.
- **A model's reply is labelled (or, in `enforce`, held) when it carries a decoy value, held
  content or a secret-shaped string; a poisoned compaction summary is held and not fed back;
  a quarantined credential's variable is left out of the children the sandbox, `jobs.detach`,
  the server launcher and the MCP launcher start; a quarantined MCP server is not connected.**
- **A decoy HTTP endpoint on loopback** (Broker and fleet daemons) turns any request to it into
  a high-confidence event and freezes the sessions that had a tool running. Its address is only
  in `credentials.endpoint` under the state root. Off: `POOLHOUSE_SENTINEL_DECOY=off` with
  `POOLHOUSE_SENTINEL_DECOY_BECAUSE`.
- **Served models are probed on a schedule** (default hourly, 18 short requests each) against the
  answers recorded the first time: a drift is a watch, a large confirmed one quarantines the
  model. Off: `POOLHOUSE_SENTINEL_CANARY=off` with `POOLHOUSE_SENTINEL_CANARY_BECAUSE`. It
  detects change, not a model that was bad at the start.
- **The event log is hash-chained** and `poolhouse security verify` finds edits, cuts and
  reordering; the head can be written down elsewhere.
- **A model that answers a fixed probe set differently from how it did at install is
  flagged.** This is not backdoor detection. A model that was bad when it was pinned, or whose
  trigger no probe contains, passes.

Release, purge and mode changes need a person at a terminal; the check against an agent is on
strings and on the environment, and code running as the owner can bypass all of it. In
`observe` mode nothing is acted on; in `guarded` (the default) only the high-confidence
signals above act; `enforce` also acts on thresholds.

## Agent workspace

`poolhouse-workspace` (`src/poolhouse/workspace/`, design in `docs/workspace.md`) lets agent
processes on one machine exchange messages and notes and avoid each other's ports, worktrees
and scratch files. It is a channel from one model's output into another model's input, so it is
treated as untrusted input.

**What listens.** Nothing. The workspace is a directory (`POOLHOUSE_WORKSPACE_HOME`, else
`<state>/workspace`, mode 0700) read and written by the commands and MCP tools of processes of
one account. There is no socket and no LAN exposure.

| Attacker | What they try | What stops it |
| --- | --- | --- |
| An agent steered by injected text | send as someone else | the sender is the owner of the token; `send` has no sender argument, and the registry stores only a SHA-256 of each secret, so reading it yields no identity |
| the same | get a rule adopted, or a person's approval claimed | every item is delivered inside an `<untrusted>` fence labelled with sender, role and `no authority`; "approved", "authorize", "from now on all agents" and "add to CLAUDE.md" patterns quarantine the item; a rule note is advice with `binding: false`; no operation edits repository documents |
| the same | get a note believed | trust is set by the service from the token and from a run of an allow-listed command, never by the writer; a lower-trust note cannot supersede a higher one; facts carry a TTL and show as stale |
| the same | leak a secret or a private term through a note or message | the write is refused, naming the rule and not the match |
| the same | flood, fill the disk | the node's quotas on sessions, tokens, boards and registrations and its cap on a log's rows, the body and subject caps the commands apply, scratch limits; a per-sender message rate and a per-recipient inbox cap are not built (docs/node.md) |
| the same | escape its scratch folder | names are plain, resolved paths are checked after following symlinks, a symlinked agent or folder directory is refused |
| the same | hold the lead's ports and branches | claims have a TTL renewed by heartbeat and are released when the owning pid is gone |
| the same | run a command through a note | the service runs a note's command only for a lead or human token, only if the owner listed its leading words in `limits.json`, with no shell, a reduced environment and a timeout; the default list is empty |
| anyone | edit the history | every board log is signed and hash-chained by the device that wrote it; the node reports a damaged log in `status` and refuses a foreign log that does not verify (docs/node.md, "Sync") |

**Not defended.** A hostile process of the same account can read the files, edit or delete the
logs (a full rewrite with recomputed hashes is undetectable) and read another process's
environment. Pattern screens miss paraphrase. The workspace labels and fences text; it does not
stop a model from obeying what it was shown.

**Operations.** Releasing quarantine, a note's verification, deleting a file and signing a grant are
a person's or need a grant, and none is offered over MCP. A session's token is read from its own
private file under the node's client folder (`--agent NAME` or `POOLHOUSE_WORKSPACE_AGENT`), from
`POOLHOUSE_WORKSPACE_TOKEN` or from `--token-file`, never from an argument.

**Private terms.** The denylist is a file outside the repository (`POOLHOUSE_WORKSPACE_DENYLIST`,
else `<state>/workspace/private-terms`), one term per line.

## Sandbox

`poolhouse.sandbox` confines a command to a deny-by-default policy (`docs/sandbox.md`): files it
may read and write, programs it may start, loopback or named ports or no network, an explicit
environment, and time, CPU, file-size and output limits. It is the second layer behind the
guard's rails and the taint rule: a command the guard allowed still cannot read a credential file
outside its allow-list, write outside its scratch directory or open a connection.

- **Where:** the shell tool (`poolhouse.sandbox.tools.SandboxedBash`), MCP servers started by
  `McpTools.stdio`, Claude Code's Bash tool in `poolhouse.harness`, and a model server when
  `POOLHOUSE_SANDBOX_SERVE=1` or `LlamaServerBackend(sandboxed=True)`.
- **Fail closed:** with no sandbox the command is not run. `AllowUnsandboxed(reason)` is the only
  way around it and is logged on every use.
- **Events:** a refusal is `sandbox.denied` on the sentinel bus (warning), with the operation and
  path; `sandbox.unavailable`, `sandbox.denials-unavailable` and `sandbox.unsandboxed` are warnings too.
- **macOS uses `sandbox-exec`, which Apple has deprecated.** This is a recorded exception
  (`docs/sandbox.md`), confined to `sandbox/seatbelt.py`; GPU workloads have no replacement yet.
- **Linux** (bubblewrap) is built and checked by its argument list only.
- `poolhouse security sandbox status|test` shows the backend and runs the guarantees.

## Live Gym and training workspace

The Gym daemon starts an installed Python interpreter with an argument list and JSON session
settings. MetaDrive uses native Bullet/Panda3D; warehouse sessions use RWARE; traffic sessions
start SUMO, and procedural traffic generation starts `netgenerate`. Closing a session terminates
its worker process group, including child simulators. These processes run as the daemon's OS
account. They inherit its environment and are not enclosed in the agent shell sandbox. They
are therefore trusted installed programs, not an isolation boundary for hostile native code.
Gym sessions do not create containers or mount host directories into them. Monitored workspace
jobs run a `poolhouse` command with literal argument strings, without a shell.

Browser routes require the UI authentication and host checks. Request bodies must be JSON
objects; session configuration and control payloads must be objects. Manual scenario filenames
are relative to the daemon job queue's files root, which the daemon supplies. Resolved paths
must remain inside that root; traversal and symlink escapes are refused. SUMO XML rejects
entities, document types and includes. This does not make an arbitrary native simulator asset
safe: import only scenario files whose source you trust. Recording camera paths and review files
are confined to their session directory; dataset exports remain under the daemon files root.

Observations, actor identifiers, scenario metadata and recorded state reach decision models as
simulation data. A decision selects from native action labels; it does not grant shell, network,
credential, role or rule access. Decision inference runs in a separate process with one outstanding request. Auto accelerator loading first acquires the maintained broker’s exclusive GPU claim; old brokers without atomic GPU/model exclusion are refused. CPU can be selected explicitly. Loading, pending, stale and abstaining results apply the environment’s explicit braking or hold control while native physics continues; they never impersonate a trained model. Results retain their original observation, sequence, actor, model revision, probabilities and latency separately from the current transition. Reset, actor selection and controller changes invalidate old results. Pause cancels decision and vision processes, releasing their device claims and serving leases, and the existing process exit guard protects it when its owning physics worker exits. Missing verified model files appear as a readiness error. Optional drone vision uses the same bounded child transport and acquires a normal serving-broker lease; it does not force GPU admission. Only captured RGB and synthetic visible-surface thermal pixels reach the vision prompt. Actor ground truth and simulator detection labels are excluded. Frame IDs, image hashes, camera metadata and model revisions accompany results; stale or superseded results cannot control another actor. Apple FastVLM safetensors and MLX/CoreML weights remain explicitly unsupported by this llama.cpp path. The default maximum input age is one second; `decision_max_age_s` can be set between one and thirty seconds. Checkpoints and
scenario names are untrusted inputs: learning checkpoints must come from the trusted Gym
artifact directory, and decision weights use the model loader's integrity checks. Frozen and
online learning change policy updates, not the daemon account's privileges.

Gym controls are browser operations, not MCP or chat tools. Human-only credential changes,
keystore access, grant minting, quarantine release, rule adoption and approval of operating
system actions are not simulation actions. Any future agent-facing simulation tool must pass
through the roles, rules and human-only floor described in [agent roles](agent-roles.md).

The Tauri window capability allows core/window-state operations and the app's close-choice and
closing handlers for its main window. The one origin that may ask is `http://127.0.0.1:<port>`
of the daemon the app opened: the static capability names the default port, and a daemon on
another port is granted that port alone when the app starts. The window refuses to navigate,
or open another window, anywhere else, so a link or redirect that reaches the page from a
model reply or a board message does not take the window off its daemon. It declares no
filesystem, shell, process-spawn or credential plugin permission, and its configuration
carries a content security policy. The packaged daemon still runs with the launching user's OS
privileges; limiting webview IPC does not sandbox the daemon.

The app takes the process on the port for its daemon only if it proves it: `/health` answers a
fresh challenge with an HMAC-SHA256 of it under a secret kept beside the daemon's settings
(`app-identity`, owner-only, never a link), which the app reads after the answer. A process
that returns the right JSON without the secret is not our daemon, and a daemon started by an
earlier version, which has no secret, is not recognised until it is restarted.

The page the daemon serves carries a content security policy of its own (`fleet/page_security.py`):
it may fetch only from itself (images and media also from `data:` and `blob:`), post no form,
embed no frame and accept no `<base>`. A model reply is rendered as formatting and text only:
a link or image in it is shown as the words and the address it names, and forms, frames, media
and styles are removed, so nothing a model writes can fetch an address or send the person
anywhere.

Board participation in Fleet uses the existing UI authorization: a signed-in pool session
or a strictly local UI on an unjoined machine. Every API request requires the UI header;
posts also require a same-origin JSON request. The maintained Board service reads the private
person token on the server and verifies its human role. Browser requests cannot supply a
sender or token. Messages pass through workspace screening, permissions and rate limits,
and remain untrusted message content. Page posts cannot write announcements. The agent
directory exposes identifiers and roles, never credentials. Requests are capped at 32 KiB.
