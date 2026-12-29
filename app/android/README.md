# The Android app

The phone runs the same app as the computer: the Tauri app of `app/src-tauri`, built for Android, and it is a node of your pools
by itself, with no computer. Its own page is the desktop's components, rendered into the app when it is built (`build.py`), with
`phone-device` adding this phone's linking, its models and a chat with its model into Pool, Models and Chat; the daemon on the phone
answers that page's `/ui/` calls. It opens on Chat, or on Pool when a `poolhouse://link` address opened it. Once a computer is
linked, the app also shows that computer's own Poolhouse pages, reached over the phone's pinned, signed connection; the pages lay
themselves out for a phone (the navigation moves to a bar at the bottom).

## The phone's own node

The service `NodeService` (foreground, `connectedDevice`, holding the Wi-Fi multicast lock) runs in a process of its own (`:node`),
apart from the app's screens and its model, and keeps two things running: the node, a thread of that process
(`app/src-tauri/src/phone_node.rs`), and the daemon, a child process running the CPython the app carries (`python_bundle.py`).

**When it runs.** A phone in a pool runs it from the moment the app is opened, and after a restart of the phone or an update of the
app with nobody opening it (`NodeStarter`: `BOOT_COMPLETED` and `MY_PACKAGE_REPLACED`; Android allows a `connectedDevice` service to
start from both). A phone in no pool starts nothing, however the app is opened (another app or a web page can open it by a
`poolhouse://link` address): **Turn on** under Pool starts the node, to found or join a pool. Swiping the app away from recents
leaves it running. **Stop** in its notification, or **Turn off** under Pool, ends it, and it stays off across restarts and updates
until it is turned on there. While it is not running the computer's screens are not drawn, and Pool's switch, linking, models and
chat still are. No wake lock is held.

**What Android does not let it do.** It cannot start before the phone's first unlock after a restart: the app's files and Keystore keys
are closed until then, and Android sends `BOOT_COMPLETED` only after it. A force-stopped app (Settings, Apps, Force stop) is started
by nothing until it is opened again. Without the notification permission the service runs, and its Stop button is not shown.

The page's `fetch()` calls go to the app
(`app/poolhouse-phone/src/shim.js`, then `app/src-tauri/src/phone_page.rs`), which asks the daemon with a session the page never
sees, and waits while the daemon is starting. Before each request the daemon proves it is the app's own, so a program that took the
port of one that stopped is given nothing.

| What listens | Where |
|---|---|
| The node: TCP for pool members and joins, UDP 7448 for hearing pools nearby | every interface of the phone, port 7447 |
| The daemon | `127.0.0.1` only, a port it picks each start, which every app on the phone reaches. Without a session, opened with a launch ticket from a file only the app reads, it answers no `/ui/` data, and `/health` only its name, its job slots, whether it is busy and the proof the app checks |
| The daemon's decoy (as on a computer) | `127.0.0.1` only, another port; it serves fake data and reports whatever asks for it |

| Key | Where it is |
|---|---|
| The node's key, and the daemon's master key | 32 random bytes each, sealed by an AES key of Android Keystore (StrongBox where there is one) that never leaves it, in the app's files that are excluded from backups |
| The link to a computer | an Android Keystore key, as under Linking |

Not on a phone yet: no graph database (`ladybug` has no Android build), so Studio's datasets and records and the activity graph say
so; model downloads and producer runtimes that need hard links fail (Android refuses `link()` in an app's files).

How a page reaches the computer: the webview loads `http://computer.localhost/ui/`, which the app's Rust half (`app/poolhouse-phone`)
serves by asking the phone's plugin (`phone`, Kotlin) to fetch it from the computer; the page's own `fetch()` calls go through the
same plugin, streamed back as they arrive. Every request is signed by the phone's key in the Keystore and sent only to the computer
whose certificate was pinned when the phone was linked, as `docs/phone-api.md` section 3 says; only `/ui/` paths are asked for. The
computer answers them as its daemon answers a signed-in window.

**The computer's side is not on this branch yet**: its Phones screen, `poolhouse phone link`, the listener and `docs/phone-api.md`
come with the phone API. Until that lands, a phone links only to the sample computer of the checks.

The computer's pages may ask the phone for nothing but their own requests; the phone's own page may link, unlink, run the model
on the phone and ask the phone's daemon. Tauri counts both pages as local (`app/src-tauri/capabilities/phone.json`), so the plugin answers each command only
from the page it belongs to (`PhonePlugin.allowed`). The webview stays on those two origins. On Android 17 the app asks for the
local network permission as soon as the phone's node is on (joining a pool and reaching its members need it), and again when it links a computer.

## Linking

On the computer open **Phones** (or run `poolhouse phone link`) and scan the code, open its `poolhouse://link` address on the
phone, or type the computer's address and the 10 characters. Any app or web page can open such an address, so the app names the
computer and asks before doing anything with one. The phone's key is made in Android Keystore (StrongBox where there is one) and
never leaves it; the computer's certificate is pinned. Once the computer has proved it knows the code, the app shows the key's
words, and it keeps the link only when you say they match the computer's. Android 17 asks once for the local network, which the
app needs to reach the computer. A scanned code is read by the app itself (ZXing, in the plugin): the WebView's own detector is a
Google Play services module that is often absent, and then reads nothing without saying so.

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

## Checking the app

A change to the phone app is proven on Poolhouse's own emulator first. A person's phone is the last check, for what the emulator
cannot show (the table below), never the first.

```
python app/android/phone_check.py --out <folder> [step ...]                                  # the emulator: the standard check
python app/android/phone_check.py --serial <serial> --out <folder> [--apk <apk>] [step ...]  # a real phone: the last check
python app/android/emulator.py [--keep-data] [--camera-image <png>]                          # only the emulator, to drive by hand
```

Run them with the project's Python, after `python app/android/build.py` has written the APK (`--apk` names another).

**The emulator.** Without `--serial` the check fetches the Android emulator and an Android 17 system image (pinned in
`android_tools.py`, checked against SHA-256, about 7 GB once unpacked) into the build's folder, or uses a computer SDK that holds
them without writing to it. The virtual device, adb's key and the emulator's files stay under the build's folder (`emulator/`),
never `~/.android`. It starts the emulator headless, on an adb server of its own that takes no USB device and finds no other
emulator, runs the steps, and stops only what it started, also when a step fails or the run is interrupted (both are guarded, so a
killed check leaves neither behind). The arm64 image is
under Google's `android-sdk-arm-dbt-license`: a computer whose SDK has not accepted it is told the `sdkmanager --licenses` to run,
and nothing accepts it for you. `emulator.py` prints the `adb` command that reaches its emulator, for anything the check does not do.

Steps: `install`, `quiet`, `home`, `models`, `scan`, `link`, `join`, `download`, `chat`, `boot`, `swipe`, `off`, `crashes`. With none named:
on the emulator `install`, `quiet`, `home`, `models`, `scan`, `link`, `join`, `boot`, `swipe`, `off`, `crashes`; on a phone `install`, `home`,
`models`, `crashes`. A step that needs the node's screens turns the node on first; on a phone it only asks its person to. `quiet`
(the emulator alone) puts the app in no pool, opens it by a `poolhouse://link` address and holds that nothing of the node runs or
listens until Turn on is pressed. `boot` founds a pool on the emulator, restarts it and holds that the node runs with the app never opened,
then force stops the app and holds that opening it runs the node again; `swipe` swipes
the app away from recents and holds that the node still runs; `off` turns the node off under Pool, restarts, holds that nothing of it
runs, and turns it on again. The three never run on a person's phone. `scan` shows the emulator's camera a
QR code of a sample computer (`core`'s `SampleDay.kt`, canned data marked as such) and links with what the app reads; `link` links by
the same link opened from outside. `join` is the real thing, a pool: a
real node in temporary state of its own founds one on this computer (`pool_computer.py`), its join code is shown to the camera, the app scans it and joins, and both sides must list each
other, the computer reaching the phone. `download` fetches the model on the phone (2.6 GB) and `chat` asks it a question. The folder
gets `report.txt`, numbered pictures of each place and step, the sample computer's log and the app's own log. The emulator's
pictures are the whole screen; a phone's are cut below the status bar, which also cuts into the app's top row.

**A real phone** is used only when `--serial` names it, and only for what the check may ask of it: it installs, opens and reads only
this app; reads the screen, taps and types only while the app is focused; takes a picture only while nothing of the system is drawn
over it (status bar cut off); never wakes or unlocks the phone and changes no setting. Where a person has to unlock or allow
something it says so once and waits.

### What the emulator cannot show

The check reads this table: a step it names is reported as `NOT CHECKABLE HERE`, never as passed, and the whole table is printed at
the end of an emulator run. Change it here and the check follows.

<!-- emulator-cannot -->
| Not shown | Steps | Why | On a real phone |
|---|---|---|---|
| Speed, memory and heat of the model on the phone | none | The emulator runs on this computer's processor and memory, so tokens a second, memory use and throttling say nothing about a phone. | `python app/android/llm/measure.py` on the phone. |
| Real camera optics | none | The emulator's camera is shown a picture file: focus, distance, glare and reading a code off a real screen are not exercised. | Scan the join code on the computer's screen with the phone. |
| The real network | none | The emulator reaches this computer at 10.0.2.2: no Wi-Fi, discovery, Tailscale, mobile data or the computer's firewall. | Link the phone to the computer over the home network and over Tailscale. |
| Android 17's local network permission | none | The emulator's image grants it unasked and does not enforce it, so a join that nobody asked permission for passes here. | Turn the node on, allow Android's question about nearby devices, and join over Wi-Fi. |
| Hardware-backed keys | none | The emulator keeps Keystore keys in software; a phone uses its secure hardware (StrongBox where there is one). | Linking on the phone uses it; nothing else checks it. |
| Exact screen drawing | none | The emulator draws the screen in software and can leave parts of the app unpainted in its screenshots (seen over the bottom bar). | Look at the screens on the phone. |
| A maker's Android | none | The emulator runs Google's own Android 17: a maker changes battery rules, permissions, the WebView and gesture areas. | `phone_check.py --serial` on the phone. |
| The first unlock after a restart | none | The emulator has no screen lock, so it is unlocked as it starts. | Restart the phone, unlock it, and see the node's notice without opening the app. |
| Long background running | none | Sleep, battery optimisation and a maker ending background work show only over hours on a phone. | Leave the app with the screen off and see that the link still works. |
<!-- /emulator-cannot -->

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
| `build.py`, `android_tools.py` | the build and the pinned tools and SDK packages it fetches |
| `emulator.py`, `phone_check.py` | Poolhouse's own emulator, and the check of the app on it or on a named phone |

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
- `tests/test_android_theme.py` holds the phone's own page to the web UI's colours; `tests/test_android_page_browser.py` holds where
  it opens and that a scanned code is read by the plugin (the plugin is canned there).
- `tests/test_android_phone_check.py` and `tests/test_android_emulator.py` hold the check to what it may ask of a phone and to
  stopping only its own emulator (canned stand-ins for `adb` and the emulator).
- **Looking at it without a computer:** `python app/android/build.py sample`, then run
  `java -cp "$(cat app/android/core/build/sample-classpath.txt)" app.poolhouse.core.SampleDayKt 7450`. It answers canned data on
  loopback for the phone API.
