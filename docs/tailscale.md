# Tailscale inside Poolhouse

Pool members on different networks reach each other over Tailscale that is part of Poolhouse: no second program, app or VPN
to install or run. The phone comes first. Tailscale carries bytes; pool membership and the node's own TLS decide access, as on
a local network.

## What is built

| Part | State |
|---|---|
| The library `app/poolhouse-tail` (`tsnet` with a C interface): macOS, Windows, Android, Linux | built by `tail_build.py` |
| Joining with an auth key, so a device needs no sign-in of its own | built |
| The Rust side, `poolhouse_node::tail` | built; used by the two-node test only |
| Two processes with their own state reaching each other | tested (`tests/test_tail_nodes.py`) against a control server on loopback |
| The pool node's member connections and listener running over it | not built |
| The join handing over an auth key; minting keys; sign-in screens | not built |
| The Android app carrying the library and handing it the network interfaces | not built |
| Shipping it in the Mac and Windows apps, and its Go licence notices | not built |
| A real account, two real networks, a real phone | not tried |

Until the rows above are built, a device crosses networks only through an installed Tailscale app
([onboarding.md](onboarding.md)).

## The choice

| Route | Verdict |
|---|---|
| Our own C library around `tsnet`, loaded into the node's process | chosen: userspace network stack, no TUN device or VPN service, cross-builds for all targets, the node sees who calls |
| `libtailscale` (Tailscale's C wrapper of `tsnet`) | not used: its README states no platform support, and its interface hands out file descriptors, which Windows does not treat as sockets |
| `tailscale-rs` (Rust) | not usable now: its README lists Android as unsupported and calls it work in progress, pre-1.0 |
| `tsnet` in a helper process | not used: forwarded connections reach the node from `127.0.0.1`, losing the caller's address, and Android would need a different shape |
| The official Tailscale app, or a private `tailscaled` | a second program or app, which the owner ruled out |

Sources, read 2026-12-28: <https://tailscale.com/kb/1244/tsnet>, <https://github.com/tailscale/libtailscale>,
<https://github.com/tailscale/tailscale-rs>. Licences: Tailscale's module is BSD 3-Clause.

What it costs: the build needs Go (and Zig for Windows, the NDK for Android), fetched and checked by `tail_build.py`; each
library is about 20 MB (8 MB compressed).

## What a person sees

Joining the pool is the sign-in. Tailscale allows that in one way: an **auth key** given to a new node signs it in with no
person involved. Somebody has to be able to make auth keys, and that takes the founder's account once.

Once, on the founder:

1. Sign in to Tailscale (a free account; any of its identity providers).
2. In the admin console, define the tag `tag:poolhouse` in the access policy.
3. In the admin console, create an OAuth client with write access to auth keys for that tag, and paste its secret into
   Poolhouse. Creating one needs the Owner, Admin, Network admin or IT admin role, which a person's own tailnet gives them.

Then, for every device that joins, nothing: the founder mints a one-off, pre-approved key tagged `tag:poolhouse` (valid one
day) and hands it over inside the join, on the connection the join code already protects. The device starts its node with it.
Tagged devices have key expiry off by default, so a phone is not asked to sign in again after 180 days.

Without step 2 and 3 each device instead shows a "Sign in to Tailscale" link and QR, once, and asks again when its key
expires (180 days by default). The link adds the device to the account of whoever opens it, so it is shown and never logged.
The founder can open a joining device's link on the founder's own screen; that is one tap per device.

A device that joins from away has no tailnet yet, so its key has to travel in the join QR itself. The QR then holds a
one-off key for a day; whoever photographs it can add one machine to the tailnet (not to the pool).

Sources: <https://tailscale.com/kb/1215/oauth-clients> (OAuth clients mint auth keys only with tags),
<https://tailscale.com/kb/1085/auth-keys> (one-off, pre-approved, tagged, 1 to 90 days; tagged devices have expiry off).
A new tailnet lets all its devices reach each other; a tailnet with its own access rules must allow `tag:poolhouse` to
`tag:poolhouse`.

## What is stored, and where

| What | Where |
|---|---|
| Each device's Tailscale node key and state | a folder of its own under Poolhouse's state, made with mode 0700; on Android, the app's private files |
| The OAuth client secret | the founder only, a private file under Poolhouse's state (mode 0600); never sent to another device, never logged |
| An auth key | not stored: passed in memory through the join into the node |

The library blanks `TS_` and `TSNET_` environment variables, so an installed Tailscale or an inherited key cannot redirect it,
drops Tailscale's log messages (they can carry the sign-in link), turns log upload and router port mapping off, and runs no
`tailscale` command. An installed Tailscale app is left as it is.

## Access

The node exists only to reach the pool. It listens on the tailnet on the port members connect to and nothing else; `tsnet` refuses
ports nothing listens on. Every connection runs the node's own TLS with pinned certificates inside it, and membership decides,
whatever Tailscale account or tag the caller has. Removing a member from the pool ends its access at once. Its machine stays
listed in the tailnet until removed in the admin console (an OAuth client with device access could do it; not built). Nothing
may admit a caller for its tailnet address.

## Not covered

* Tailscale's coordination server sees account emails, machine names, operating systems, addresses, public keys and access
  times; its relays carry encrypted packets when no direct path exists. Neither sees pool content.
* Whoever controls the tailnet can add machines to it. They reach that port and meet the node's TLS.
* A member other than the founder holds no OAuth secret, so it cannot mint a key; it asks the founder, or shows the link.
* Guests and phones that are not pool members are not addressed here.
* A stolen OAuth secret mints keys for `tag:poolhouse` until revoked in the admin console.
* The Windows library has not been loaded on Windows, and the Android library has not run in the app.
* Which Tailscale plans include OAuth clients was not confirmed from their documentation.

## What the library does on Android

Android denies an app the lookup Go uses to list network interfaces, so before the node starts the app hands the list to
`ph_tail_set_interfaces`, and again when the network changes. No VPN permission is asked for.
