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

## Not yet on Windows

- **No sandbox.** A model server runs as your user, with your network and your files. A coding agent that must be
  confined does not start: [the sandbox](sandbox.md) says why.
- **The installer.** A Windows installer for the desktop application is separate work.

## Linux tests from a Windows computer

WSL is one way to have a Linux to test on: `scripts/test-on-linux` and `scripts/setup-wsl-dev`
([testing](agent-testing.md)). Poolhouse itself does not run there for a Windows user.
