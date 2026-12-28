# The Android app

The phone runs the same app as the computer: the Tauri app of `app/src-tauri`, built for Android, and it is a node of your pools
by itself, with no computer. Its own page is the desktop's components, rendered into the app when it is built (`build.py`), with
`phone-device` adding this phone's linking, its models and a chat with its model into Pool, Models and Chat; the daemon on the phone
answers that page's `/ui/` calls. Once a computer is linked, the app also shows that computer's own Poolhouse pages, reached over the
phone's pinned, signed connection; the pages lay themselves out for a phone (the navigation moves to a bar at the bottom).

## The phone's own node

The service `NodeService` (foreground, `connectedDevice`, holding the Wi-Fi multicast lock) keeps two things running while the app is
installed and was opened since the phone started: the node, a thread of the app's process (`app/src-tauri/src/phone_node.rs`), and
the daemon, a child process running the CPython the app carries (`python_bundle.py`). The page's `fetch()` calls go to the app
(`app/poolhouse-phone/src/shim.js`, then `app/src-tauri/src/phone_page.rs`), which asks the daemon with a session the page never
sees, and waits while the daemon is starting.

| What listens | Where |
|---|---|
| The node: TCP for pool members and joins, UDP 7448 for hearing pools nearby | every interface of the phone, port 7447 |
| The daemon | `127.0.0.1` only, a port it picks each start; `/ui/` needs a session opened with a launch ticket from a file only the app reads |
| The daemon's decoy (as on a computer) | `127.0.0.1` only, another port; it serves fake data and reports whatever asks for it |

| Key | Where it is |
|---|---|
| The node's key, and the daemon's master key | 32 random bytes each, sealed by an AES key of Android Keystore (StrongBox where there is one) that never leaves it, in the app's files that are excluded from backups |
| The link to a computer | an Android Keystore key, as under Linking |

Not on a phone yet: no graph database (`ladybug` has no Android build), so Studio's datasets and records and the activity graph say
so; model downloads and producer runtimes that need hard links fail; the node does not start with the phone, and Android's deep
sleep pauses it.

How a page reaches the computer: the webview loads `http://computer.localhost/ui/`, which the app's Rust half (`app/poolhouse-phone`)
serves by asking the phone's plugin (`phone`, Kotlin) to fetch it from the computer; the page's own `fetch()` calls go through the
same plugin, streamed back as they arrive. Every request is signed by the phone's key in the Keystore and sent only to the computer
whose certificate was pinned when the phone was linked, as `docs/phone-api.md` section 3 says; only `/ui/` paths are asked for. The
computer answers them as its daemon answers a signed-in window (the computer's side is the phone listener, not on this branch).

The computer's pages may ask the phone for nothing but their own requests; the phone's own page may link, unlink, run the model
on the phone and ask the phone's daemon. Tauri counts both pages as local (`app/src-tauri/capabilities/phone.json`), so the plugin answers each command only
from the page it belongs to (`PhonePlugin.allowed`). The webview stays on those two origins. On Android 17 the app asks for the
local network permission the first time it links or reaches the computer.

## Linking

On the computer open **Phones** (or run `poolhouse phone link`) and scan the code, open its `poolhouse://link` address on the
phone, or type the computer's address and the 10 characters. Any app or web page can open such an address, so the app names the
computer and asks before doing anything with one. The phone's key is made in Android Keystore (StrongBox where there is one) and
never leaves it; the computer's certificate is pinned. Once the computer has proved it knows the code, the app shows the key's
words, and it keeps the link only when you say they match the computer's. Android 17 asks once for the local network, which the
app needs to reach the computer.

The link keeps what you have seen and the theme. It stores no conversation, is excluded from backups, and talks to nothing but the
linked computer.

## Build and install

The app runs on Android 12 or later. The build needs an Android SDK (`platforms;android-37.0`, `build-tools;36.0.0`,
`platform-tools` and the NDK r29), a JDK 25 or newer (the on-device model library's classes are Java 25, and the llm module's unit
tests load them on the JVM), Gradle, the Tauri command line and Rust with its Android target. It fetches whatever the computer lacks
the first time (`android_tools.py`): each a pinned release checked against its SHA-256 (Rust through `rustup`, which checks the
release's own sums), kept in the build's own folder, never written into an SDK, JDK or Rust that is yours. The SDK packages are
Google's and are under its terms (`https://developer.android.com/studio/terms`); the build says so when it fetches them.

The APK also carries CPython for Android and the daemon (`python_bundle.py`): python.org's Android package and libffi, each pinned
by SHA-256, and the versions and digests of `src/poolhouse/requirements.lock`. Python publishes no Android wheel of `psutil`, `cffi`
or `cryptography`, so the build compiles the three with the NDK and Rust, once for each set of pins.

```
python app/android/build.py          # the checks of :core and :llm, and the debug APK
python app/android/build.py lint     # the same with Android lint
python app/android/build.py test     # the checks only
```

The Gradle project is `app/src-tauri/gen/android` (Tauri's Android project, with `:core`, `:llm` and the plugin `phone` from this
folder); the Tauri command line compiles the Rust half for the phone and runs that project. The build keeps what it fetched (`sdk`,
`jdk`, `gradle`, `tauri-cli`, `rustup`, `cargo`), Gradle's cache and the debug key in `~/.cache/poolhouse-android` (on Windows
`%LOCALAPPDATA%\poolhouse-android`), never in Poolhouse's state folder; `--home DIR` moves them. With downloads off
(`POOLHOUSE_INSTALL_AT_NEED=off`, or a LAN-only download source) it fetches nothing and names what is missing. The APK is
`app/src-tauri/gen/android/app/build/outputs/apk/universal/debug/app-universal-debug.apk`, signed with that debug key, so a later
build updates the installed app. Install it with a phone that has wireless or USB debugging on: `adb install -r <apk>`, or copy it to
the phone and open it. A release APK needs `ANDROID_SIGNING_STORE` and `ANDROID_SIGNING_PASSWORD` for a keystore whose alias is
`poolhouse-preview`.

## Checking it on a phone

```
python app/android/phone_check.py --serial <serial> --apk <apk> --out <folder> [step ...]
```

`adb` and `aapt2` come from the SDK the build uses (`--sdk DIR` names another); the check fetches `platform-tools` the first time.

Steps: `install`, `home`, `models`, `download`, `chat`, `reinstall`, `crashes`; with none named, install, home, models and
crashes. It writes `report.txt`, pictures and the app's own log to the folder. It installs, opens, removes and reads only this
app; it reads the screen, taps and types only while the app is focused, takes a picture only while nothing of the system is drawn
over it (status bar cut off), never wakes or unlocks the phone and changes no setting. Where a person has to unlock or allow
something it says so once and waits. `reinstall` removes the app, which also removes its link and settings, and then needs the
person to open the models folder to the new install.

## Layout

| Where | What |
|---|---|
| `app/src-tauri` | the app, the same crate as the computer's (`src/lib.rs` is the phone's entry), and its Android project `gen/android` |
| `python_bundle.py`, `python_launcher.c`, `wheels` | the CPython and packages the APK carries, and the interpreter's entry |
| `app/poolhouse-phone` | the Rust half of the phone's plugin: the `computer` scheme, the fetch shim, which addresses the webview may show |
| `phone` | the Kotlin half: the link (Keystore key, pinned certificate), the signed requests, and the model on the phone |
| `core` | plain Kotlin, no Android class: the phone API's shapes (`api/`), linking and signing (`link/`), pinned TLS (`net/`), the app's state (`store/`) |
| `llm` | a model on the phone: its download, chat and pool use |
| `app/phone/dist` | the desktop's shell and components, rendered at build time (`build.py`, with `web/components/phone-device.html` first); not committed |

## Code from the pool

The link's key stays in the plugin (`phone`) and is used only by the app's own process; `llm` is given only `ComputerLink`, a call of
the linked computer, never the key. The phone's daemon answers only the phone, so other members send it no jobs. Whatever one day runs code received from it must run in a
separate isolated process (`android:isolatedProcess`, which has no permissions, no files of the app and no Keystore key) at the
app's own target SDK.

## Checks

- `python app/android/build.py test` runs `core`'s tests on a JVM: the bytes of linking and signing against
  `tests/fixtures/phone-api-vectors.json` (computed by Python, checked by `tests/test_android_phone_api.py`), and the client,
  the stream and the state against a real TLS 1.3 server that verifies every signature, time and nonce; and `llm`'s.
- `cargo test -p tauri-plugin-poolhouse-phone` holds the addresses the webview may show and the paths the scheme serves.
- `tests/test_android_theme.py` holds the phone's own page to the web UI's colours.
- `tests/test_android_phone_check.py` holds the phone check to what it may ask of a phone (a canned stand-in for `adb`).
- **Looking at it without a computer:** `python app/android/build.py sample`, then run
  `java -cp "$(cat app/android/core/build/sample-classpath.txt)" app.poolhouse.core.SampleDayKt 7450`. It answers canned data on
  loopback for the phone API.
