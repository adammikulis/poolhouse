"""The launchd plist, systemd units and Windows task XML for a role, rendered as bytes."""

from __future__ import annotations

import os
import plistlib
import subprocess
import xml.etree.ElementTree as ET

from poolhouse import runtime_identity

from .autostart_manifest import ROLE_INFO, SCHEDULED, Role

__all__ = ["render"]

_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"


def _plist(role: Role, scope: str, user: str) -> bytes:
    restart, logs = role.restart, role.logs
    unit: dict[str, object] = {
        "Label": role.label, "ProgramArguments": runtime_identity.launch_argv(list(role.argv)), "RunAtLoad": True,
        "WorkingDirectory": role.workdir, "EnvironmentVariables": dict(role.environment),
        "StandardOutPath": logs["stdout"], "StandardErrorPath": logs["stderr"],
        "ThrottleInterval": restart["backoff_s"], "ExitTimeOut": 30, "ProcessType": "Background",
    }
    if role.role == "pool-daemon":
        unit["KeepAlive"] = {"SuccessfulExit": False}
    else:
        unit.update(StartInterval=role.restart["interval_s"], LowPriorityIO=True, Nice=10)
    if scope == "system":
        unit["UserName"] = user
    return plistlib.dumps(unit, sort_keys=True)


def _q(text: str) -> str:
    """One systemd word: quoted, with the characters systemd expands written out literally."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"'


def _service(role: Role, scope: str, user: str) -> bytes:
    restart = role.restart
    daemon = role.role == "pool-daemon"
    target = "multi-user.target" if scope == "system" else "default.target"
    lines = ["[Unit]", f"Description=poolhouse {role.role.replace('-', ' ')}"]
    if daemon:
        lines += ["After=network-online.target", "Wants=network-online.target",
                  f"StartLimitIntervalSec={restart['interval_s']}", f"StartLimitBurst={restart['burst']}"]
    lines += ["", "[Service]", f"Type={'simple' if daemon else 'oneshot'}"]
    if scope == "system":
        lines.append(f"User={user}")
    lines += [f"WorkingDirectory={_q(role.workdir)}"]
    lines += [f"Environment={_q(f'{k}={v}')}" for k, v in sorted(role.environment.items())]
    lines += [f"ExecStart={' '.join(_q(a) for a in role.argv)}", "NoNewPrivileges=yes",
              "TimeoutStopSec=30", "StandardOutput=log", "StandardError=log",
              "LogRateLimitIntervalSec=30s", "LogRateLimitBurst=1000"]
    if daemon:
        lines += ["Restart=on-failure", f"RestartSec={restart['backoff_s']}",
                  "", "[Install]", f"WantedBy={target}"]
    else:
        lines += ["Nice=10", "TimeoutStartSec=3600"]
    return ("\n".join(lines) + "\n").encode()


def _timer(role: Role) -> bytes:
    name = f"{ROLE_INFO[role.role]['service']}.service"
    return ("[Unit]\n"
            f"Description=poolhouse {role.role.replace('-', ' ')} schedule\n\n"
            "[Timer]\n"
            "OnBootSec=120\n"
            f"OnUnitActiveSec={role.restart['interval_s']}\n"
            "Persistent=true\n"
            "RandomizedDelaySec=120\n"
            f"Unit={name}\n\n"
            "[Install]\n"
            "WantedBy=timers.target\n").encode()


def _sub(parent: ET.Element, tag: str, text: str = "") -> ET.Element:
    child = ET.SubElement(parent, f"{{{_NS}}}{tag}")
    child.text = text or None
    return child


def _account(user: str) -> str:
    """The account a task names, DOMAIN\\user as Windows itself reports it: the environment is not read, so a task prepared in one
    shell matches when it is verified from another. ``user`` as given on another platform."""
    if os.name != "nt" or not user:
        return user
    import win32api

    return win32api.GetUserNameEx(2)  # NameSamCompatible


BATTERY_SETTINGS = ("DisallowStartIfOnBatteries", "StopIfGoingOnBatteries")


def _task(role: Role, user: str) -> bytes:
    """The task, naming the user it logs on and runs as: a logon trigger for no one in particular is refused to a standard account."""
    ET.register_namespace("", _NS)
    user = _account(user)
    task = ET.Element(f"{{{_NS}}}Task", version="1.2")
    triggers = _sub(task, "Triggers")
    logon = _sub(triggers, "LogonTrigger")
    _sub(logon, "Enabled", "true")
    if user:
        _sub(logon, "UserId", user)
    if role.role in SCHEDULED:
        timed = _sub(triggers, "TimeTrigger")
        repeat = _sub(timed, "Repetition")
        _sub(repeat, "Interval", f"PT{role.restart['interval_s'] // 3600}H")
        _sub(repeat, "StopAtDurationEnd", "false")
        _sub(timed, "StartBoundary", "2000-01-01T00:00:00")
    principal = _sub(_sub(task, "Principals"), "Principal", "")
    if user:
        _sub(principal, "UserId", user)
    _sub(principal, "LogonType", "InteractiveToken")
    _sub(principal, "RunLevel", "LeastPrivilege")
    settings = _sub(task, "Settings")
    _sub(settings, "MultipleInstancesPolicy", "IgnoreNew")
    _sub(settings, "StartWhenAvailable", "true")
    for name in BATTERY_SETTINGS:   # both default to true: a host that stops on battery is not one that is always running
        _sub(settings, name, "false")
    _sub(settings, "ExecutionTimeLimit", "PT0S" if role.role == "pool-daemon" else "PT2H")
    if role.role == "pool-daemon":
        again = _sub(settings, "RestartOnFailure")
        _sub(again, "Interval", "PT1M")
        _sub(again, "Count", str(role.restart["burst"]))
    run = _sub(_sub(task, "Actions"), "Exec")
    _sub(run, "Command", role.argv[0])
    _sub(run, "Arguments", subprocess.list2cmdline(list(role.argv[1:])))
    _sub(run, "WorkingDirectory", role.workdir)
    return ET.tostring(task, encoding="utf-16", xml_declaration=True)


def render(role: Role, platform: str, scope: str, user: str) -> dict[str, bytes]:
    """Each unit kind ``role`` installs on ``platform`` mapped to its file bytes."""
    if platform == "darwin":
        return {"plist": _plist(role, scope, user)}
    if platform == "win32":
        return {"task": _task(role, user)}
    out = {"service": _service(role, scope, user)}
    if role.role in SCHEDULED:
        out["timer"] = _timer(role)
    return out
