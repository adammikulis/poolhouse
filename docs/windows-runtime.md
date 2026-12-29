# Windows runtime

Poolhouse on Windows runs natively: the `poolhouse` command starts the daemon as a Windows process and opens the
interface in your default browser at `http://127.0.0.1:8770/ui/`. It needs no WSL distribution, and there is no launch
through one.

The daemon keeps its identity, launch secret and settings on the Windows side, under `POOLHOUSE_HOME`
(`%USERPROFILE%\.poolhouse` by default). Windows has no owner-and-mode bits, so their privacy is their access lists:
a key another account may read, or a folder another account may write, is refused.

The desktop window attaches to the daemon already answering on its port, else starts the one it carries, and signs in
with the secrets that daemon writes.

Starting Poolhouse changes no firewall rule. Where the inbound rule that lets your other devices reach it is missing, it
says so with the one line to run in an administrator prompt. Models download only when you choose one in the interface,
and the server that runs them is installed the first time it is needed.

## The installer

The Windows download holds a setup (`Poolhouse_<version>_x64-setup.exe`). It installs for the signed-in user into
`%LOCALAPPDATA%\Poolhouse`, with no administrator prompt: the window, the daemon it starts (`poolhouse-headless.exe`,
which carries its own Python and the pool node) and `poolhouse.cmd`, the `poolhouse` command. `PATH` is left as it is;
`install.ps1` prints the line that adds the folder.

An update downloads the next release, verifies its signature and runs its setup over the copy, so the window and the
daemon change together and the window reopens. The setup first stops this copy's daemon and the node; your pool, keys and
settings are in `%USERPROFILE%\.poolhouse` and stay. Uninstalling from Windows' list of apps does the same and leaves
that folder. The release build installs the setup on a Windows runner and uses it (`packaging/windows_proof.py`).

The setup adds no firewall rule. `install.ps1` adds them when its shell is already an administrator's.

## Not yet on Windows

- **A sandbox for coding agents that does less.** A coding agent writes only its working copy, but its network is not confined, it reads what you
  read and can end your programs ([the design](design-isolated-launcher.md), 5.4). A model server runs as your user, unconfined.
  Until network and reads are confined it starts no agent for a job worker or on another person's model (a guest connection).
- **A signed setup.** The setup is not signed with a Windows publisher certificate, so Windows may warn before running a
  downloaded one.

## Linux tests from a Windows computer

WSL is one way to have a Linux to test on: `scripts/test-on-linux` and `scripts/setup-wsl-dev`
([testing](agent-testing.md)). Poolhouse itself does not run there for a Windows user.
