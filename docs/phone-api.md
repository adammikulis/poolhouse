# The phone API

The contract between the Poolhouse computer and the phone app (`app/android`). A linked phone directs the computer: it sees the
pool's devices, follows and stops work, starts and stops models, talks to a live Claude Code session and to local agent jobs,
and, only when switched on, lends its own model to the pool. The computer side is `src/poolhouse/fleet/phone/` and
`src/poolhouse/phone_mailbox.py`. This page replaces the approval protocol of [phone-approval.md](phone-approval.md): that node
listener (port 7449) has no caller and the app does not use it.

Version: `api` 1. A field this page does not name is ignored; a client ignores fields it does not know.

## 1. Transport

- HTTPS on port **7450** of the computer, TLS 1.3, one self-signed P-256 certificate. The phone trusts exactly that
  certificate: it compares the SHA-256 of the certificate's DER bytes (the **pin**, 64 lowercase hex digits) and ignores
  names, dates and certificate authorities.
- The computer listens on its loopback, home-network (private and link-local) and Tailscale (`100.64.0.0/10`,
  `fd7a:115c:a1e0::/48`) addresses only, and drops any connection from a public address. It listens only while a link code is
  open or a phone is linked.
- The phone keeps every address it was given and tries them in order (home network first, then Tailscale).
- One request for each connection or HTTP/1.1 keep-alive. Bodies are JSON with `Content-Length`; chunked bodies are refused.
- Every answer is `{"ok": true, "result": ...}` or `{"ok": false, "error": {"code": "...", "message": "one plain sentence"}}`.

| Status | `code` | Meaning |
|---|---|---|
| 400 | `invalid` | the request is not understood |
| 401 | `unlinked` | this phone is not linked (or was removed): go to the linking screen |
| 401 | `signature` | the signature, time or nonce was refused; read `/hello` for the computer's time and sign again |
| 403 | `refused` | a rule refuses it; the message says why |
| 404 | `missing` | no such thing |
| 409 | `conflict` | the state does not allow it now |
| 413 | `too_large` | over a size limit |
| 429 | `slow_down` | over a rate limit |
| 501 | `unavailable` | this computer cannot do it |

## 2. Linking

On the computer the person opens **Phones** in the app (or runs `poolhouse phone link`) and gets a QR code and a typed code.
The code is single use and lasts 10 minutes.

**QR content** (an Android intent link, UTF-8, query values percent-encoded, `at` repeated):

```
poolhouse://link?v=1&pin=<64 hex>&code=<10 characters>&at=192.168.1.4%3A7450&at=100.101.2.3%3A7450&name=Studio&expires=1790000000
```

**Typed entry:** the person types an address (`192.168.1.4` or `host:port`; 7450 when no port) and the code, shown as
`ABCDE-FGHJK`. Normalise the code: uppercase, drop everything but letters and digits. The alphabet is
`23456789ABCDEFGHJKMNPQRSTVWXYZ`. For typed entry the phone has no pin yet: it connects, accepts the certificate it sees,
computes the pin from it, and keeps that pin only after checking the computer's `proof` below.

**The phone's key:** ECDSA P-256 in Android Keystore, not exportable, no user authentication needed per signature (the app may
lock itself behind a biometric). `key` is base64 (standard, padded) of the public key's X.509 SubjectPublicKeyInfo DER
(`PublicKey.getEncoded()`). Signatures are `SHA256withECDSA`, DER, base64.

**The code key:** `K = PBKDF2-HMAC-SHA256(password = normalised code, salt = "poolhouse/phone-link/v1|" + pin, iterations =
200000, 32 bytes)`.

`POST /phone/v1/link` (no signature headers):

```json
{"name": "Pixel", "key": "<base64 SPKI>", "proof": "<base64 HMAC-SHA256(K, M)>", "signature": "<base64 ECDSA over M>"}
```

`M` is UTF-8 of `"poolhouse/phone-link/v1\n" + pin + "\n" + key + "\n" + name`. `name` is 1 to 48 characters, no control
characters.

Result:

```json
{"phone": "ph-0123456789ab", "computer": "Studio", "words": "7f3a 91c2 d04e 5b18 a6c3 7e20",
 "proof": "<base64 HMAC-SHA256(K, 'poolhouse/phone-linked/v1\n' + pin + '\n' + key + '\n' + phone)>"}
```

The phone **must** check `proof` (it shows the answering computer knows the code, so nobody sits between them) before it keeps
the pin and the phone id. `words` are the first 24 hex digits of SHA-256 of the key's DER, in groups of four; the app and the
computer's Phones screen both show them.

A wrong code is `403 refused`. Ten failures from one address in ten minutes get `429`.

`GET /phone/v1/hello` (no signature): `{"service": "poolhouse-phone", "api": 1, "computer": "Studio", "now_ms": 1790000000000,
"linking": true}`.

## 3. Signing every request

Every other request carries:

| Header | Value |
|---|---|
| `Poolhouse-Phone` | the phone id |
| `Poolhouse-Time` | the computer's time in milliseconds (phone clock plus the offset learned from `/hello`) |
| `Poolhouse-Nonce` | 16 to 48 characters of `A-Za-z0-9_-`, never repeated |
| `Poolhouse-Signature` | base64 ECDSA over the string below |

```
poolhouse/phone-request/v1\n<pin>\n<phone id>\n<METHOD>\n<path with query, exactly as sent>\n<time>\n<nonce>\n<hex SHA-256 of the body>
```

Joined with single `\n`, no trailing newline; the body hash of an empty body is the SHA-256 of nothing. The computer refuses a
time more than 120 seconds off or from before its listener started, and a nonce it has seen. There is no token and no cookie:
without the key nothing is read or done. Removing the phone on the computer takes effect at the next request and closes its
streams.

## 4. Endpoints

All under `/phone/v1`. Times are Unix seconds (numbers) unless a name ends in `_ms`.

### Phone and pool

| Request | Result |
|---|---|
| `GET /me` | `{"phone", "name", "words", "computer", "linked_at", "pool_use": false}` |
| `DELETE /me` | unlinks this phone; `{"removed": true}` |
| `GET /devices` | `{"pool": {"name", "governed", "policy"} or null, "devices": [Device], "note": ""}` |
| `POST /pool/pause` `{"for": "2h" or "", "reason": ""}` | pauses work on every reachable computer: `{"reached", "total", "machines": [...]}` |
| `POST /pool/resume` `{}` | the same shape |

`Device`:

```json
{"id": "<64 hex or machine id, or 'phone:ph-...'>", "name": "Studio", "kind": "computer", "this_computer": true,
 "online": true, "busy": false, "paused": false, "paused_because": "", "slots": 1, "free": 1, "queued": 0,
 "room": "48 GB", "gpu": "Apple M4 Max", "serving": ["model-name:8080"], "models": ["name"], "version": "0.3.0",
 "address": "", "last_seen": 1790000000.0}
```

A computer row also carries, only when known: `"memory": {"used_bytes", "total_bytes"}`, `"cpu_load"` (0 to 1) and
`"gpus": [{"name", "memory_used_bytes", "memory_total_bytes", "load"}]` (each inner field only when known).

A linked phone appears with `"kind": "phone"`, `"pool_use": true|false` and `"models"` holding its offered model while it is
offering one. A pool member that does not answer is listed with `"online": false`.

### Models on this computer

| Request | Result |
|---|---|
| `GET /models` | `{"can_serve": true, "installed": [{"path", "name", "size_bytes"}], "running": [{"port", "models": [..], ...}]}` |
| `POST /models/start` `{"path": "<from installed>", "context": 32768}` | the running row (201). `context` is optional |
| `POST /models/stop` `{"port": 8080}` | `{"running": [...]}` |

### Jobs

`state` is `queued`, `preparing`, `running`, `done`, `failed`, `stopped` or `interrupted`; `cancellable` is true for the first
three. Rows also carry `by` (who asked), `returncode` and `elapsed_s` when they have them.

| Request | Result |
|---|---|
| `GET /jobs` | `{"jobs": [{"id", "name", "state", "submitted_at", "started_at", "finished_at", ...}]}` (the daemon's own job rows) |
| `GET /jobs/{id}` | one row |
| `GET /jobs/{id}/log?tail=200` | `{"log": "text"}` (at most 64 KiB, the newest lines) |
| `POST /jobs/{id}/stop` `{}` | the row |

### Jobs with a schedule

The path keeps the word the app speaks (`/scheduled`); it lists the jobs of this computer that have a schedule
([schedules.md](schedules.md)).

| Request | Result |
|---|---|
| `GET /scheduled` | `{"available": true, "jobs": [Row]}`, the computer's own rows (always an `id`; show the other fields it has) |
| `GET /scheduled/{id}` | `{"job": Row, "log": "text"}` |
| `POST /scheduled/{id}/cancel` `{}` | `{"cancelled": true}` |

### Projects and starting work

| Request | Result |
|---|---|
| `GET /projects` | `{"projects": [{"id", "name", "path", "connected": true}]}`: the project folders this computer knows |
| `POST /delegates` `{"project": "<id from /projects>", "task": "text", "edit": false, "model": ""}` | `201` `{"name": "<agent job>", "said": "..."}`: starts a job of kind `agent` on that project (`poolhouse job start`); it appears in `/delegates` and `/sessions`. `task` is 1 to 8000 characters; `model` is optional |

Anything else is started by telling a session (a Claude session in the project, say). Test runs have no endpoint of their
own in api 1: they show as `progress` in the session that runs them.

### Agent jobs (local agents)

The paths and the session kind keep the word the app speaks (`delegates`, `delegate`); they name the jobs of kind `agent`
([glossary](glossary.md)).

| Request | Result |
|---|---|
| `GET /delegates` | `{"runs": [Run]}`, newest first: the computer's own agent job rows (`name`, `state`, `doing`, `task`, `model`, `lead`, `started`, `seconds`, `edit`, `answer`) |
| `GET /delegates/{name}?after=0` | `{"run": Run, "events": [...], "next": 12, "more": false}`; call again with `after=next` to follow |
| `POST /delegates/{name}/stop` `{}` | `{"stopped": true, "said": "..."}` |

### Sessions: every agent is a conversation (the app's first screen)

Every agent the computer can see is a session, listed and talked to like any conversation: Claude Code sessions, their
subagents (running and finished), local agent jobs, and the other agents on the workspace board, on this computer or another.
Discovery is automatic; nobody registers one. `parent` gives the tree. The model on the phone itself is the app's own entry:
the computer does not list it.

| Request | Result |
|---|---|
| `GET /sessions` | `{"sessions": [Session], "note": ""}`, the most recently active first; ended sessions older than 7 days are left out |
| `GET /sessions/{id}` | `{"session": Session}` |
| `GET /sessions/{id}/events?after=<cursor>` | `{"events": [Event], "next": "<cursor>", "more": false}`. Without `after`: the newest 200 events. With the last `next`: only what is new |
| `POST /sessions/{id}/messages` `{"text": "..."}` | `{"message": "m-...", "state": "queued", "mode": "wake", "note": "..."}`; `409` when `mode` is `none` |
| `POST /sessions/{id}/questions/{question}/answer` `{"answers": {"<question text>": "<option label or your own words>"}}` | `{"answered": true}` |
| `POST /sessions/{id}/stop` `{}` | stops an agent job: `{"stopped": true, "said": "..."}`; `409` for a session that has no stop (a Claude session is stopped by asking it) |

`Session`:

```json
{"id": "claude-<uuid>", "kind": "claude", "title": "get a great android app going", "agent": "claude-db43eb",
 "model": "claude-opus-5-5", "project": "poolhouse", "device": "Studio", "this_computer": true, "parent": null,
 "state": "working", "mode": "wake", "note": "", "active_at": 1790000000.0, "last_text": "…the newest reply…",
 "waiting": 0}
```

| `kind` | What | `id` |
|---|---|---|
| `claude` | a Claude Code session | `claude-<session uuid>` |
| `subagent` | a subagent a Claude session spawned; `parent` is that session | `subagent-<session uuid>-<agent id>` |
| `delegate` | a job of kind `agent` (a local-model agent) | `delegate-<name>` |
| `agent` | any other agent the board knows (Codex, OpenCode, Pi, a session on another computer) | `agent-<board name>` |

`state` is `working`, `idle`, `asking`, or `ended`. `mode` says what sending does, and `note` says it in one sentence to
show above the send box:

| `mode` | Meaning |
|---|---|
| `wake` | delivered now; an idle session starts working |
| `next_step` | delivered at the agent's next tool call or the end of its turn |
| `via_parent` | the agent has finished or cannot be reached directly: its lead session is given the message to pass on (or resume it) |
| `next_turn` | waits until someone or something gives the session its next turn |
| `none` | cannot receive a message here; `note` says why (hide the send box) |

A message waits at most 24 hours, then is dropped with a `dropped` event. `text` is 1 to 8000 characters.

`Event`: `{"id": "t:81233:0", "at": 1790000000.0, "type": "...", ...}`. `id` is unique within the session (use it to
de-duplicate); events arrive oldest first.

| `type` | Extra fields | Meaning |
|---|---|---|
| `prompt` | `text`, `from` (`computer`, `phone`, `lead`) | what the agent was told |
| `message` | `message`, `text` | what a phone sent that is not delivered yet |
| `delivered` | `message` | the session received it |
| `dropped` | `message`, `text` (why) | it will not be delivered |
| `reply` | `text` | what the agent said |
| `progress` | `text` | one line on a tool the agent ran (and `ok: false` when it failed) |
| `question` | `question`, `questions: [{"question", "header", "multiSelect", "options": [{"label","description"}]}]`, `expires_at` | the agent asks; answer before `expires_at` or it is asked at the computer |
| `answered` | `question`, `by` (`phone` or `computer`) | the question is closed |
| `notice` | `text`, `kind` (`permission`, `ended`, `delegate`) | something to know, such as a permission prompt waiting at the computer |

Permission prompts of Claude Code are **not** answered from the phone: a `notice` with `kind: "permission"` says one waits at
the computer.

### Inbox

| Request | Result |
|---|---|
| `GET /inbox` | `{"questions": [{"session", "question", "questions", "expires_at", "asked_at"}], "notices": [Event with "session"]}`: what waits for the person, and the 50 newest notices |

### Stream

`GET /stream` (signed like any request) answers `text/event-stream`, from now on:

```
event: session
data: {"session":"claude-…","event":{"id":"t:81233:0","at":1790000000.0,"type":"reply","text":"Done."}}

event: changed
data: {"what":["sessions"]}

: ping
```

`session` carries one new event of one of the 40 most recently active sessions; `changed` says which lists to read again
(`devices`, `models`, `jobs`, `delegates`, `sessions`, `inbox`; `devices` only for a change to a linked phone, so read
`/devices` again while that screen is open). There is no replay: after (re)connecting, read each open session's events from its last
`next`. A `: ping` comes at least every 15 seconds; reconnect after 40 silent seconds. The computer closes a stream after 10
minutes (reconnect and sign again) and at once when the phone is removed. At most 3 streams for each phone.

## 5. Using the phone in the pool (off by default)

One switch for each phone, **off** when linked, stored on the computer, changeable from the phone and from the computer's
Phones screen. It covers everything the pool may ask of a phone: its model (this section) now, and running code and tests when
the phone becomes a full pool node (designed separately; linking and directing stay as they are). While it is off the computer sends the phone no request, shows no model for it and refuses its model calls.
Directing, sessions and chat do not depend on it.

| Request | Result |
|---|---|
| `GET /pool-use` | `{"enabled": false, "offering": false, "model": null, "queued": 0}` |
| `POST /pool-use` `{"enabled": true}` | the same shape. Turning it off cancels every request in hand at once |

While it is on and the app can answer, the app keeps one long poll open. Polling is what makes the model available; a phone
that has not polled for 45 seconds is offline. The runtime (LiteRT-LM or llama.cpp) is the app's business: the computer sends
chat messages and takes text back.

`POST /model/next`:

```json
{"model": {"id": "gemma-3n-e4b", "name": "Gemma 3n", "runtime": "litert-lm", "context": 32768, "max_output": 4096},
 "blocked": "", "wait_s": 25}
```

`runtime` is `litert-lm` or `llama.cpp`; `context` 256 to 1048576, the window the app really serves; `max_output` 1 to 8192;
`wait_s` 0 to 25; `id` and `name` 1 to 80 printable characters. A non-empty `blocked` (at most 120 characters, such as
"too hot" or "on battery") says the phone cannot take work now: the computer shows it on the Phones screen and sends nothing. Result `{"request": null, "enabled": true}` when there is nothing, `enabled: false` (answered at
once) when pool use is off: stop polling. Otherwise:

```json
{"request": {"id": "r-0123456789abcdef", "model": "gemma-3n-e4b",
             "messages": [{"role": "system", "content": "..."}, {"role": "user", "content": "..."}],
             "max_tokens": 512, "temperature": 0.7, "deadline": 1790000600.0},
 "enabled": true}
```

`role` is `system`, `user` or `assistant`; `content` is a string. **Api 1 is text only: no tools, tool calls or images.** The
computer refuses a pool request that carries tools and ignores tool calls a phone sends.

`POST /model/requests/{id}` sends the answer in order, many times:

```json
{"seq": 0, "text": "Hello", "done": false}
{"seq": 1, "text": "", "done": true, "finish_reason": "stop", "usage": {"prompt_tokens": 12, "completion_tokens": 3}}
{"seq": 2, "error": "out of memory"}
```

`seq` starts at 0 and rises by one. `finish_reason` is `stop` or `length`. The result is `{"continue": true}`; `continue: false` means stop generating (the asker left, or pool use was turned off). Send a piece at
least every 60 seconds (batch tokens: no more than about 10 posts a second).

Limits: 2 requests waiting or running for each phone, 30 requests a minute, 1 MiB and 256 messages a request, 16 KiB a
piece, 1 MiB an answer, 90 seconds to the first post, 90 seconds between posts, 10 minutes in all.

**What a pool request holds is private.** It can carry code and files an agent read. The app **must** keep a request and its
answer in memory only: never written to storage, a log, a crash report, a notification, the clipboard or a backup, and
dropped as soon as the last post is accepted, the computer says `continue: false`, or the switch goes off. The computer keeps
them in memory only too and never logs them.

**What a phone returns is untrusted model output.** The computer passes it to the asker as text from a model and runs nothing
of it. No agent job uses a phone model in api 1, so nothing a phone returns can act; a later agent job may run a phone's
tool calls only inside its own sandbox, and never without one. A coding agent job needs a window of at
least 65536 tokens: a phone model below that is for questions and short work.

**The pool's side** (not for the app): `POST /infer/v1/chat/completions?poolhouse_model=phone:<phone id>` on the daemon, with
the daemon's own member authentication, takes an OpenAI chat request and answers it (streamed as `data:` chunks when
`"stream": true`).

## 6. What reaches which agent

The computer connects the projects it knows to phones by itself when a phone is linked (and the Phones screen turns each one
off or adds another; `poolhouse phone connect --project DIR`). Connecting writes hooks into that project's own
`.claude/settings.local.json`, never the user's global settings. [phone-sessions.md](phone-sessions.md) says how delivery
works and what cannot be done.

| Agent | While working | While idle or finished |
|---|---|---|
| Claude Code session in a connected project | `next_step` | `wake`; a session open since before the project was connected is `next_turn` until its next turn; a closed one is `none` |
| Claude Code session elsewhere | `none` (history is shown) | `none` |
| Subagent in a connected project | `next_step` (at the end of its turn) | `via_parent` (through its live lead); `none` when the lead is closed |
| Running agent job | `next_step`: the owner's message (`agent_job_steer.from_person`), after its next tool call; its history shows it sent and delivered | `none` once ended |
| Codex, OpenCode, Pi | `none`: they have no supported way to take the person's input yet | `none` |
| Any agent on another computer | `none`: link the phone to that computer | `none` |

## 7. Limits

| What | Limit |
|---|---|
| Connections | 48 at once, 12 from one address |
| Request headers | 100 lines, 15 seconds |
| Body | 64 KiB (`/model/requests`: 128 KiB) |
| Signed requests | 900 a minute for each phone |
| Messages and answers | 30 a minute for each phone |
| Unsigned requests (`hello`, `link`) | 60 a minute from one address |
| Linked phones | 8 |

## 8. Audit

Every link, removal, message, answer, start, stop, pause, pool-use change and app session goes to the page's own audit
(`fleet.ui.UI.record`, the same record as a sign-in), as `phone.<action>` with the phone and the target. Message texts are
not in it.

## 9. The whole app

A linked phone also opens the computer's whole app (the page and every `/ui` route) on the same listener, under the same
pinned certificate. Nothing outside `/ui` is passed, and a request that is neither of the two below is refused before it
reaches the page: the listener lends its loopback address to no one but a linked phone.

- **Signed:** the app signs each `/ui` request as in section 3 (the path with its query as sent, the body's own bytes)
  and sends no cookie. The listener checks it and attaches that phone's own page session. Send the page's own
  `X-Poolhouse-UI: 1` as its scripts do. This is the way for a webview whose requests the app makes itself.
- **Cookie:** `POST /ui-session` `{}` answers `{"path": "/phone/v1/ui/enter?ticket=...", "expires_in": 60}`. One `GET` of
  that path within 60 seconds answers `303` to `/ui/` with the page's session cookie (`Secure`, `HttpOnly`,
  `SameSite=Strict`); a plain webview then carries it. A ticket opens one session.

Either session is the page's own, credentialed (origin `linked-phone`) and the owner's: the phone's signature speaks for
them. Removing the phone ends its sessions at once. A request to the page carries up to 64 MiB, and a streamed answer
arrives as it is written. The webview must pin the certificate as the link does.
