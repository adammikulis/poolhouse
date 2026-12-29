# Tailscale inside Poolhouse

Pool members on different networks reach each other over Tailscale that is part of Poolhouse: no second program, app or VPN
to install or run. The phone comes first. Tailscale carries bytes; pool membership and the node's own TLS decide access, as on
a local network.

## What is built

| Part | State |
|---|---|
| The library `app/poolhouse-tail` (`tsnet` with a C interface): macOS, Windows, Android, Linux | built by `tail_build.py`; the packaged app carries it; an installed wheel builds it the first time it is wanted |
| The release build failing when a bundle's library is absent or does not load | built (`packaging/bundle_check.py`, `packaging/windows_proof.py`) |
| The founder's one-time setup, a screen on the Pool tab ("Reach devices away from home") | built (`poolhouse.pool_tailscale`); not tried with a real account |
| The join handing over a one-off auth key | built: minted after the founder accepts the join, collected once |
| Members reached over the tailnet when a direct dial fails, both ways, with the node's pinned TLS inside | built (`app/poolhouse-node/src/net/overlay.rs`); tested with two nodes and a control server on loopback |
| A removed member loses the path; a device that leaves its pool deletes its node; the founder deletes the tailnet device | built and tested |
| The Android app carrying the library and handing it the network interfaces | built into the APK build; see Not covered |
| Go licence notices | `tail_build.py` writes `NOTICES.txt` beside each library; it ships with the library, in the APK's assets, and as `tailscale-notices.txt` beside and inside the desktop app |
| A real account, two real networks, a real phone | not tried |

A device reached over the tailnet was added on the same network or by an address it could already reach: joining from away is not
built (below).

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

Once, on the founder (Pool, Reach devices away from home):

1. Sign in to Tailscale (a free account; any of its identity providers).
2. In the admin console's Access controls, add the tag and replace the default rule (source `*`, every device reaches every
   device) with these two, so the owner's own devices keep full access and a pool device reaches only other pool devices on the
   pool's port:
   `"tagOwners": {"tag:poolhouse": ["autogroup:admin"]}`, `{"src": ["autogroup:member"], "dst": ["*"], "ip": ["*"]}`,
   `{"src": ["tag:poolhouse"], "dst": ["tag:poolhouse"], "ip": ["tcp:7447"]}`.
3. Under Trust credentials (OAuth clients), create an OAuth client that writes auth keys and devices and reads the policy
   file, with that tag, and paste its client ID and secret into Poolhouse. Creating one needs the Owner, Admin, Network admin or IT admin role, which a person's own tailnet gives them.

Before any key, the founder reads the policy through the API and makes none while a rule lets a tagged device reach more than
that, or while any part of the policy is one it does not understand; the screen says which. Then, for every device that joins with a code, nothing: once the founder has accepted the join
it mints a one-off, pre-approved key tagged `tag:poolhouse` (usable for 5 minutes), which the new device collects once over its
authenticated connection while it is still a member. The key is made while the device is asking, and one that waits more than five
seconds is dropped and made again after another look at the policy. When a member is removed or leaves, the founder deletes its device from the tailnet; when the founder
leaves, it deletes the pool's devices and forgets the client. The founder's app does this while it runs.

Without the setup the pool works as before: members reach each other on the networks they share.

A device that joins from away has no tailnet yet, so its key would have to travel in the join QR itself. That is not built: add
the device on the founder's network first.

Sources: <https://tailscale.com/kb/1215/oauth-clients> (OAuth clients mint auth keys only with tags),
<https://tailscale.com/kb/1085/auth-keys> (one-off, pre-approved, tagged, 1 to 90 days; tagged devices have expiry off).
A new tailnet lets all its devices reach each other; a tailnet with its own access rules must allow `tag:poolhouse` to
`tag:poolhouse`.

## What is stored, and where

| What | Where |
|---|---|
| Each device's Tailscale node key and state | a folder of its own under Poolhouse's state, made with mode 0700; on Android, the app's private files |
| The OAuth client ID and secret | the founder only, wrapped under the OS keystore like other stored credentials; sent only to Tailscale's API, never logged |
| An auth key | not stored: passed in memory through the join into the node |

The library blanks `TS_` and `TSNET_` environment variables, so an installed Tailscale or an inherited key cannot redirect it,
drops Tailscale's log messages (they can carry the sign-in link), turns log upload and router port mapping off, and runs no
`tailscale` command. An installed Tailscale app is left as it is.

## Access

The node exists only to reach the pool. It listens on the tailnet on the port members connect to and nothing else; `tsnet` refuses
ports nothing listens on. Every connection runs the node's own TLS with pinned certificates inside it, and membership decides,
whatever Tailscale account or tag the caller has. Removing a member from the pool ends its access at once. The founder's app then deletes
its machine from the tailnet. Nothing
may admit a caller for its tailnet address.

## Not covered

* Tailscale's coordination server sees account emails, machine names, operating systems, addresses, public keys and access
  times; its relays carry encrypted packets when no direct path exists. Neither sees pool content.
* Whoever controls the tailnet can add machines to it. They reach that port and meet the node's TLS.
* A member other than the founder holds no OAuth secret, so a device that joins through its window gets no key.
* A device joining under an `open` pool without a code gets no key.
* A member learns another's tailnet address from the members it syncs with.
* Inside the process each tailnet connection is carried through a loopback socket pair, of which only the node's own end is
  accepted; TLS runs end to end inside it.
* Guests and phones that are not pool members are not addressed here.
* A stolen OAuth secret mints keys for `tag:poolhouse` until revoked in the admin console.
* No packaged desktop app has joined a tailnet: the release build loads the library and lists the interfaces, no more. The
  Android library has not run in the app on an emulator or phone.
* An installed wheel fetches Go (and Zig on Windows) to build the library, so it needs a download source. No Go is pinned for
  an Intel Mac or for Linux on arm64.
* Which Tailscale plans include OAuth clients was not confirmed from their documentation.

## What the library does on Android

Android denies an app the lookup Go uses to list network interfaces, so before the node starts the app hands the list to
`ph_tail_set_interfaces`, and again when the network changes. No VPN permission is asked for.
