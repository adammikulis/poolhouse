# Calls between devices of a pool

Design. Words follow [glossary.md](glossary.md). Built in two changes: the calls themselves, then `fleet.remote.Member` moves onto them and the HTTPS
member path is deleted with it.

## The path

A device calls another device's daemon through the two nodes. Nothing new listens: the calls use the node's listener (TCP 7447, TLS 1.3, both ends
showing their device certificates) and each node's local socket (a named pipe on Windows).

`caller's process` -> its node (local socket) -> serving device's node (7447) -> serving daemon (a local connection the daemon opened to its node)

One call is one connection at every hop. After the opening frames it carries one HTTP request and its reply as bytes, both directions at once, and
neither node reads them.

| Step | Frame |
|---|---|
| Proof | `relay_challenge` on the local connection: the process sends a nonce; the node answers its own nonce and an HMAC of both under the relay key |
| Daemon waits | `relay_serve`, held until a call arrives (or 20 s: "none yet"). The answer names the calling member (fingerprint, name, pool), and from then on the connection is the call |
| Caller asks | `relay_call` with a device: the answer is ok, or why not. After ok the connection is the call |
| Node to node | `relay` on a new 7447 connection |
| The member cannot be dialed | `relay_back` with a ticket down the member's `attach` connection; the member dials and sends `relay_pickup` with the ticket |

## Who is calling

The serving node takes the member from the TLS handshake and writes it to its daemon before any byte of the caller's. The daemon takes identity from
that frame alone: headers, paths and bodies are data, whatever they claim. No address accepts a member's identity, so another process has nowhere to
write one.

## Who may call, and who may serve

The relay key is 32 random bytes the node keeps in its state folder (`node/relay.key`), in protected state: a sandboxed command cannot read it.

- `relay_call` and `relay_serve` need an HMAC over the node's nonce under the key. A registered session is not enough, and a key or certificate of a
  process's own proves nothing.
- The process checks the node's HMAC first, so a program that takes the socket's name while no node runs hands nobody a member.
- One daemon serves at a time: while the process that waits is alive, another is refused.
- An unsandboxed process of the same user can read the key, as it can the device's other secrets.

## Ends, cancel and back-pressure

- Nothing relies on a half-close, on macOS as on Windows. A request ends where HTTP says (`Content-Length` or chunked). A reply has a
  `Content-Length` or chunked framing, and one that closes before its framing says it is over is a cut reply and raises.
- Closing the connection is cancel. It ends the call at every hop. The daemon watches its end while it has nothing to write, and ends the model request.
- Each hop copies with blocking writes, so a slow reader slows the writer. A write that makes no progress for 120 s ends the call.
- Windows: the pipe is opened overlapped by Python, so one thread can write while another reads and either can be cancelled; the node writes with a
  timeout and a cancel; a busy pipe is retried.

## Removal, restart and devices that only dial

- Removing a member ends its calls on both sides, as it drops its `attach` connection.
- A node restart ends every call. The daemon connects again, and the caller sees a cut reply.
- A member that only dials (behind NAT) is called through its `attach` connection as above. Two devices neither of which can dial the other do not
  reach each other.

## Limits

| Calls held at once | Most |
|---|---|
| by one member | 16 |
| from one address | 32 |
| by all members | 48 |

Calls count inside the listener's places (48 per address, 128 in all), so sync, `attach` and test shards keep places. The node holds neither its lock
nor an update guard while it copies. The daemon counts member calls apart from its loopback connections, and members' model requests hold at most all
but one slot of a served model.

## What the second change deletes and keeps

Deleted: compute service bindings (the binding parts of `services.rs`, the secrets of `service_pool.py`, `board/service_binding.py`), the member
branch of `callers.Screen` and `Member`'s TLS pinning. There is no fallback: a device whose node does not know `relay` is reported as "update the
other device".

Kept: the daemon's `--lan` listener, for browsers. A phone that runs a node calls as any member does. Test shards are node operations already.
