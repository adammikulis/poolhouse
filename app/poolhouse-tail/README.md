# The Tailscale node

A Go package around Tailscale's `tsnet`, built as a C shared library (macOS arm64, Windows amd64, Android arm64) to be loaded
into the pool node's own process: no second program, app or VPN, and no loopback proxy, so the node sees who is calling.
The design is [docs/tailscale.md](../../docs/tailscale.md). Tailscale carries the bytes; pool membership decides access.

```
python app/poolhouse-tail/tail_build.py macos-arm64 android-arm64 windows-amd64 linux-amd64
python app/poolhouse-tail/tail_build.py host --out <folder>                          # this computer's, into a folder
python app/poolhouse-tail/tail_build.py test                                      # offline, against a test control server
python app/poolhouse-tail/harness/load.py app/poolhouse-tail/out/macos-arm64/libpoolhousetail.dylib
python app/poolhouse-tail/harness/android.py --adb <adb> --serial <serial>
```

The two harnesses ask Tailscale's control server for a sign-in link and sign in to nothing.

## How it reaches a device

`packaging/build.py --bundle` builds this computer's library and the daemon carries it with its notices; the release build asks
every bundled daemon to load it (`packaging/bundle_check.py`, `packaging/windows_proof.py`). The wheel carries this source and
`android_tools.py` in `poolhouse/_tail`, and `poolhouse.pool_tailscale` builds the library from it the first time it is wanted.

## The C interface

`ph_tail_start(dir, device, control, auth_key, &error)` returns a node (both texts may be empty); then `status`, `sign_in`, `sign_out`, `listen`, `accept`, `dial`,
`caller`, `read`, `write`, `deadline`, `close` (of a node, listener or connection), `set_interfaces`, `interfaces` and `free`,
all `ph_tail_`-prefixed. `cshared/main.go` documents the failure values; the build writes the header beside the library.

## Android

An app may not list interfaces the way Go does (tailscale issue 17311), so before `ph_tail_start` the app calls
`ph_tail_set_interfaces` with `{"default": "wlan0", "interfaces": [{"name", "index", "mtu", "up", "loopback",
"point_to_point", "multicast", "addresses": ["10.0.2.16/24"]}]}`, and again whenever the network changes.

## What the library does to its process

It blanks the `TS_` and `TSNET_` variables of the environment (they would join the node elsewhere), turns off port mapping and
log upload, and drops Tailscale's own messages, which carry the sign-in link.
