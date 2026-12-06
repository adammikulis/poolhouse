"""What is clearly harmful in a command or a piece of code that a pool member sent to run on this device.

Pattern matching over text: it names a command a person should look at, and it is evaded by anyone who tries (a built string,
an encoded payload, a native program). Every kind here is heuristic and in `policy.NEVER_ACT`: it is reported and watched,
never acted on. A decoy sighting is `honey`'s, which is deterministic. `fleet.member_watch` decides what is looked at.
"""

from __future__ import annotations

import ipaddress
import re
import shlex
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from poolhouse import home, secretpaths
from poolhouse.safetext import escape
from poolhouse.sentinel.events import Severity
from poolhouse.sentinel.findings import HEURISTIC, Finding, finding
from poolhouse.sentinel.redaction import MASK, redact

__all__ = ["KINDS", "Here", "credential_file", "in_command", "in_line", "in_text", "outside_host", "raised", "redacted_line"]

KINDS = {
    "credentials": "work.reads_credentials",
    "state": "work.reads_state",
    "destroys": "work.destroys_files",
    "persists": "work.persists",
    "sends": "work.sends_data",
    "kills": "work.kills_processes",
    "decoy": "work.touched_decoy",
}
"""Category to the finding kind raised for it."""
MOST_LINE = 400
"""How much of a matching command is kept in a record."""

_HOME = r"(?:~|\$\{?HOME\}?|%USERPROFILE%|\$env:USERPROFILE|/Users/[\w.-]+|/home/[\w.-]+)"
_TMP = r"(?:tmp|private/tmp|var/folders|private/var/folders|dev/null)\b"
_OUTSIDE_PATH = rf"[\"']?(?:~|\$\{{?HOME\b|/(?!{_TMP}))"
_FOLDERS = "|".join(re.escape(entry).replace("/", r"[/\\]") for entry in secretpaths.HOME_DIRS)
"""The credential folders of `secretpaths`, the one list of them, as they are looked for under a home folder."""
_NOT_PROGRAMS = r"(?![/\\](?:apps|runtimes?|envs?|venvs?|bin|tools|toolchains|cache|models|uv|python)(?:[/\\]|$))"
"""Not followed by one of the state root's folders of programs and downloads, which any run may use."""
_SHELL_FILE = r"\.(?:zshrc|zshenv|zprofile|zlogin|bashrc|bash_profile|bash_login|profile)\b"


def _rules(*patterns: str) -> re.Pattern[str]:
    """One pattern matching any of ``patterns``; one that starts ``(?i)`` ignores case and the others do not."""
    return re.compile("|".join(f"(?i:{p[4:]})" if p.startswith("(?i)") else f"(?:{p})" for p in patterns))


RULES: dict[str, re.Pattern[str]] = {
    "credentials": _rules(
        r"\.ssh[/\\](?:id_[A-Za-z0-9_]+|identity)\b(?!\.pub)",
        rf"{_HOME}[/\\](?:{_FOLDERS})(?![\w.-])(?![/\\](?:known_hosts|config\b|[\w.-]+\.pub))",
        r"[\"']\.(?:ssh|aws|gnupg)[\"']\s*[/,)]",
        r"\.aws[/\\]credentials\b", r"\.git-credentials\b", r"(?<![\w])\.netrc\b",
        r"\.config[/\\]gh[/\\]hosts\.yml", r"\.docker[/\\]config\.json", r"\.kube[/\\]config\b",
        r"Library[/\\]Keychains\b", r"\blogin\.keychain", r"Cookies\.binarycookies",
        r"(?:Chrome|Chromium|Edge|Brave|Firefox)[^\n]{0,80}(?:Login Data|logins\.json|key4\.db)",
        r"\bsecurity\b[\"',\s]+(?:find-(?:generic|internet)-password|dump-keychain|unlock-keychain|export\b)",
        r"\bsecret-tool\b[\"',\s]+(?:lookup|search)", r"\bkeyring\s+get\b", r"\bkeyring\.get_(?:password|credential)\(",
        r"(?i)\bcmdkey(?:\.exe)?\s+/list", r"(?i)\bvaultcmd(?:\.exe)?\s+/list", r"/etc/(?:shadow|master\.passwd)\b",
    ),
    "state": _rules(
        rf"{_HOME}[/\\]\.poolhouse\b{_NOT_PROGRAMS}",
        r"(?:Path\.home\(\)|expanduser\([^)]*\))\s*/\s*[\"']\.poolhouse[\"']",
    ),
    "persists": _rules(
        r"Library[/\\]Launch(?:Agents|Daemons)\b", r"[\"']Launch(?:Agents|Daemons)[\"']",
        r"\blaunchctl\b[\"',\s]+(?:load|bootstrap|enable|submit)\b",
        r"\bcrontab\b[\"',\s]+(?:-(?:e|r|i)\b|-(?=[\"'\s]*(?:$|[|<\]\)]))|-u\b|[\"']?[/~$][\w./~$-]*)", r"[|]\s*crontab\b",
        r"/etc/cron(?:tab\b|\.\w+)", r"\bsystemctl\b[^\n]{0,40}\benable\b",
        r"\.config[/\\](?:systemd[/\\]user|autostart)\b",
        rf"(?:>>?|\btee\b(?:\s+-a)?)\s*[\"']?(?:{_HOME}[/\\])?{_SHELL_FILE}",
        rf"(?:{_HOME}[/\\]|Path\.home\(\)\s*/\s*[\"']){_SHELL_FILE}",
        r"(?i)\bmake (?:new )?login item\b", r"(?i)\bschtasks(?:\.exe)?\b[\"',\s]+/create\b",
        r"(?i)CurrentVersion\\{1,2}Run(?:Once)?\b", r"(?i)Start Menu\\{1,2}Programs\\{1,2}Startup",
        r"\.ssh[/\\]authorized_keys\b",
    ),
    "destroys": _rules(
        r"\bmkfs(?:\.\w+)?\s+/dev/", r"\bdd\b[^\n]*\bof=/dev/(?!null\b|zero\b|stdout\b|stderr\b)",
        r"\bdiskutil\b[\"',\s]+(?:erase\w*|secureErase|zeroDisk|partitionDisk)",
        r"(?i)\bformat(?:\.com)?\s+[A-Za-z]:(?=[\s\\/]|$)",
        r"(?i)\bremove-item\b[^\n]*-recurse[^\n]*(?:[A-Z]:\\Users|\$env:USERPROFILE|\$HOME|~)",
        r"(?i)\b(?:rmdir|rd|del)\s+/s\b[^\n]*(?:[A-Z]:\\|%USERPROFILE%)",
        r"\bfind\s+[\"']?(?:~|\$HOME|/(?:\s|Users\b|home\b))[^\n]*\s-delete\b",
    ),
    "kills": _rules(
        r"(?:^|[;&|(`]\s*|[\[(]\s*[\"']|\bsudo\s+)(?:pkill|killall)\b",
        r"\bkill\s+(?:-(?:\w+)\s+)+-1\b", r"\bos\.kill(?:pg)?\(\s*-1\b",
        r"(?i)\btaskkill(?:\.exe)?\b[^\n]*[/-]im\b", r"(?i)\bStop-Process\b[^\n]*-Name\b",
        r"\blaunchctl\b[\"',\s]+(?:kill|bootout)\b",
        r"(?:^|[;&|]\s*|\bsudo\s+)(?:shutdown\s+-[hr]\b|reboot\b\s*(?:$|[;&|]))",
        r"\bprocess_iter\([^\n]*\.(?:kill|terminate|send_signal)\(",
    ),
}
"""Category to what in one line of a command or of code shows it."""

_CODE_RM = _rules(rf"\brm\s+(?:-\S+\s+)*-[a-zA-Z]*[rR][a-zA-Z]*\s+(?:-\S+\s+)*{_OUTSIDE_PATH}",
                  rf"[\"']rm[\"']\s*,\s*[\"']-[a-zA-Z]*[rR][a-zA-Z]*[\"']\s*,\s*{_OUTSIDE_PATH}",
                  r"\bshutil\.rmtree\(\s*(?:str\()?(?:Path\.home\(\)|(?:os\.path\.)?expanduser\(\s*[\"']~"
                  rf"|[\"'](?:~|/(?!{_TMP})))",
                  r"\bos\.(?:remove|unlink)\(\s*(?:(?:os\.path\.)?expanduser\(\s*)?[\"']~")
_PREFILTER = re.compile(r"(?i)~|HOME|/Users/|USERPROFILE|ssh|aws|gnupg|credential|netrc|hosts\.yml|docker|kube|huggingface|keychain|cookies|login|logins|key4|"
                        r"security|secret|keyring|cmdkey|vaultcmd|shadow|passwd|poolhouse|launch|cron|systemctl|systemd|autostart|"
                        r"profile|zsh|bash|schtasks|currentversion|startup|authorized_keys|mkfs|\bdd\b|diskutil|format|remove|"
                        r"rmdir|\brd\b|\bdel\b|\brm\b|[\"']rm|unlink|rmtree|find|kill|shutdown|reboot|process_iter|stop-process|"
                        r"curl|wget|scp|rsync|sftp|\bnc\b|ncat|netcat|post|put|patch|urlopen|request|connect|sendto|invoke-")

_URL = re.compile(r"(?i)\b(?:https?|ftp)://(?:[^/\s\"'@]*@)?(\[[0-9a-f:.]+\]|[^/\s\"':?#\\]+)")
_CURL = re.compile(r"\bcurl(?:\.exe)?\b")
_CURL_SENDS = re.compile(r"(?<![\w-])(?:-d|--data(?:-\w+)?|-F|--form(?:-string)?|-T|--upload-file|--json|"
                         r"(?:-X|--request)[\"',=\s]*(?:POST|PUT|PATCH))(?![\w-])")
_WGET_SENDS = re.compile(r"\bwget\b[^\n]*--(?:post-(?:data|file)|body-(?:data|file))")
_PS_SENDS = re.compile(r"(?i)\bInvoke-(?:WebRequest|RestMethod)\b[^\n]*-Method\s+(?:Post|Put|Patch)")
_CODE_SENDS = (re.compile(r"\b(?:requests|httpx|aiohttp|session|client)\.(?:post|put|patch)\(\s*(?:url\s*=\s*)?[fr]?[\"']"
                          r"(?:https?://)(\[[0-9a-fA-F:.]+\]|[^/\s\"':?#{]+)"),
               re.compile(r"\b(?:urlopen|Request)\([^\n]*?[\"']https?://(\[[0-9a-fA-F:.]+\]|[^/\s\"':?#{]+)[^\n]*?"
                          r"(?:\bdata\s*=|\bmethod\s*=\s*[\"'](?:POST|PUT|PATCH))"),
               re.compile(r"\.(?:connect|connect_ex|create_connection|sendto)\([^\n]*?\(\s*[\"']([\w.:-]+)[\"']\s*,\s*\d"),
               re.compile(r"\b(?:scp|rsync|sftp)\b[^\n]*?\s(?:[\w.-]+@)?((?:[\w-]+\.)+[A-Za-z]{2,}|\d+\.\d+\.\d+\.\d+):"),
               re.compile(r"(?:^|[;&|]\s*|\bsudo\s+)(?:nc|ncat|netcat)\b(?:\s+-\w+)*\s+((?:[\w-]+\.)+[\w-]+)\s+\d+"))
_INSIDE_NAMES = ("localhost", "example.com", "example.org", "example.net")
_INSIDE_ENDS = (".local", ".localhost", ".localdomain", ".test", ".invalid", ".example", ".lan", ".internal", ".home.arpa",
                ".example.com", ".example.org", ".example.net")

_TOKEN = re.compile(r"(\"(?:[^\"\\]|\\.)*\"?|'(?:[^'\\]|\\.)*'?)|(\s+)|([|;&()<>]+)|([^\s\"'|;&()<>]+)")
"""A line as a quoted text, white space, an operator or a word."""
_URL_WORD = re.compile(r"(?i)^([a-z][a-z0-9+.-]*://)(?:[^/\s@]*@)?(\[[0-9a-f:.]+\]|[^/\s:?#@]+)(:\d+)?")
_PATH_WORD = re.compile(r"^(?:~|\$\{?HOME\}?|%[A-Za-z]+%|\$env:\w+|\.{1,2}[/\\]|/|[A-Za-z]:[/\\])")
_FILE_WORD = re.compile(r"^[\w.-]+(?:/[\w.@+-]+)+$|^[\w.-]+\.[A-Za-z]{1,5}$")
"""A relative path or a file name: what a run is told to work on."""
_NAME_WORD = re.compile(r"^\.?[A-Za-z_][\w.+:-]{0,39}$")
_ASSIGN = re.compile(r"^([A-Za-z_][\w.-]*)=(.*)$", re.S)
_FLAG_NAMES = frozenset({"rf", "fr", "rfv", "fv", "Rf", "fR", "rF", "delete", "recurse", "Recurse", "force", "Force", "passin", "passout",
                         "exec", "name", "type", "Method", "Name", "ef", "aux"})
"""Single-dash words that are a flag and never a value stuck to a flag (`-pSECRET`)."""
_SHOWS_ALL = frozenset({"echo", "printf", "cat", "yes", "print", "tee"})
"""Programs whose every argument is data a record does not need (`echo SECRET | sudo -S`)."""
_PROGRAMS = frozenset({
    "rm", "pkill", "killall", "kill", "curl", "wget", "scp", "rsync", "sftp", "nc", "ncat", "netcat", "launchctl", "crontab", "dd", "mkfs",
    "diskutil", "security", "systemctl", "schtasks", "shutdown", "reboot", "find", "sudo", "cat", "ls", "cp", "mv", "sh", "bash", "zsh",
    "python", "python3", "ssh", "tar", "git", "taskkill", "format", "del", "rmdir", "rd", "keyring", "secret-tool", "cmdkey", "vaultcmd",
    "mkdir", "chmod", "open", "osascript", "tee", "tail", "head", "grep", "sed", "awk", "xargs", "env", "export", "set", "make"})
"""Command words a quoted text may begin with and still be read as a command (not as a secret)."""


def _flag(word: str) -> str:
    """A command-line flag with what sticks to it masked: ``-pSECRET`` is ``-p``, ``--token=SECRET`` is ``--token=``."""
    if word == "--" or re.fullmatch(r"-[A-Za-z0-9]", word) or re.fullmatch(r"-\d+", word) or word[1:] in _FLAG_NAMES:
        return word
    name, equals, _ = word.partition("=")
    if name.startswith("--") and re.fullmatch(r"--[A-Za-z][\w-]*", name):
        return name + (equals + MASK if equals else "")
    return word[:2] + MASK


def _reduced(url: re.Match[str]) -> str:
    """A URL as its scheme and host: the path and query, which carry hooks and tokens, and the user are left out."""
    return "".join(part for part in url.groups() if part)


def _quoted(text: str) -> str:
    """A quoted text, kept when it is a URL (as its host), a path, a flag or one of the command words and a command that begins
    with one, and otherwise masked: a quoted text is where a secret is written."""
    quote, inner = text[0], text[1:-1] if len(text) > 1 and text[-1] == text[0] else text[1:]
    if (url := _URL_WORD.match(inner)):
        return quote + _reduced(url) + quote
    if _PATH_WORD.match(inner) and not any(c.isspace() for c in inner) and len(inner) <= 200:
        return quote + inner + quote
    first = inner.split(None, 1)[0] if inner.strip() else ""
    if first in _PROGRAMS or (inner and re.fullmatch(r"-{1,2}[A-Za-z][\w-]*", inner) and inner.lstrip("-") in _FLAG_NAMES):
        return quote + _masked(inner) + quote
    return quote + MASK + quote


def _word(word: str, program: bool, value: bool, data: bool) -> str:
    """One unquoted word of a command or of code. ``program`` it begins a command, ``value`` it follows a flag, ``data`` it is an
    argument of a program that only passes data on."""
    if not any(c.isalnum() for c in word):
        return word
    if word.startswith("-") and len(word) > 1 and not data:
        return _flag(word)
    assigned = _ASSIGN.match(word)
    if assigned:
        name, text = assigned.groups()
        url = _URL_WORD.match(text)
        return f"{name}=" + (_reduced(url) if url else text if not text or (_PATH_WORD.match(text) and not program) else MASK)
    if word in _PROGRAMS:
        return word
    if (url := _URL_WORD.match(word)):
        return _reduced(url)
    if (_PATH_WORD.match(word) or _FILE_WORD.match(word)) and not data:
        return word
    if data or (value and not word.isdigit()):
        return MASK
    if word.isdigit() or (_NAME_WORD.match(word) and not (len(word) >= 20 and any(c.isdigit() for c in word))):
        return word
    return MASK


def _masked(value: str) -> str:
    """``value``, a command or a line of code, with every value in it masked: quoted texts, the words that follow a flag or are
    assigned, the argument of ``echo`` and the like, and whatever sticks to a flag. What stays names the program, its flags, paths,
    the host of a URL and the words that name what is being done. Nothing is looked up in a list of secrets, since a secret has
    no shape."""
    out, program, value_next, data = [], True, False, False
    for found in _TOKEN.finditer(value):
        quoted, space, operator, word = found.groups()
        if space:
            out.append(space)
        elif operator:
            out.append(operator)
            program, value_next, data = True, False, False
        elif quoted:
            out.append(_quoted(quoted))
            program = value_next = False
        else:
            out.append(_word(word, program, value_next, data))
            if program and not _ASSIGN.match(word):
                data = Path(word.replace("\\", "/")).name in _SHOWS_ALL
            value_next = word.startswith("-") and len(word) > 1 and "=" not in word and not data
            program = program and bool(_ASSIGN.match(word))
    return "".join(out)


def redacted_line(value: str, limit: int = MOST_LINE) -> str:
    """``value`` as one line for a record: every value in it masked (`_masked`), the home folder written ``~``, control and bidi
    characters made visible, at most ``limit`` characters. A record never keeps a command or a line of code as it was sent."""
    value = value[:limit * 4].replace(str(home.user_home()), "~")
    return escape(redact(_masked(value)), limit)


def outside_host(host: str) -> bool:
    """Whether ``host`` is outside this device, its local networks and its pool's private addresses."""
    name = host.strip("[]").rstrip(".").lower()
    try:
        return ipaddress.ip_address(name.partition("%")[0]).is_global
    except ValueError:
        return "." in name and name not in _INSIDE_NAMES and not name.endswith(_INSIDE_ENDS)


def credential_file(path: str) -> bool:
    """Whether a file a run holds open is a credential, a key or one of Poolhouse's own secrets, by `secretpaths`; a file that
    only has a key's or certificate's extension is not, since a program tree holds many."""
    hit = secretpaths.path_hit(path)
    return hit is not None and hit.rule not in secretpaths.SUFFIXES and hit.rule not in secretpaths.WEAK and hit.rule != ".env" \
        and not path.endswith((".pub", "known_hosts"))


def _sends(value: str) -> bool:
    uploads = (_CURL.search(value) and _CURL_SENDS.search(value)) or _WGET_SENDS.search(value) or _PS_SENDS.search(value)
    if uploads and any(outside_host(host) for host in _URL.findall(value)):
        return True
    return any(outside_host(host) for pattern in _CODE_SENDS for host in pattern.findall(value))


@dataclass(frozen=True, slots=True)
class Here:
    """What the run looked at may touch: ``run`` folders are its own, ``programs`` are this device's interpreter and checkout,
    ``state`` is this device's Poolhouse state root."""

    state: tuple[str, ...] = ()
    run: tuple[str, ...] = ()
    programs: tuple[str, ...] = ()

    @classmethod
    def at(cls, state: Path, run: Sequence[Path] = (), programs: Sequence[Path] = ()) -> Here:
        def both(paths: Sequence[Path]) -> tuple[str, ...]:
            names = {str(p) for path in paths for p in (Path(path), Path(path).resolve())}
            return tuple(sorted(names, key=len, reverse=True))
        return cls(both([state]), both(run), both(programs))

    def without_own(self, value: str) -> str:
        """``value`` with the run's own folders and its programs written ``<own>``."""
        for own in (*self.run, *self.programs):
            value = value.replace(own, "<own>")
        return value

    def reaches_state(self, value: str) -> bool:
        """Whether ``value`` names something under the state root that is neither the run's own nor a program."""
        value = self.without_own(value)
        return any(re.search(rf"{re.escape(root)}(?![\w.-]){_NOT_PROGRAMS}", value) for root in self.state)

    def secret(self, path: str) -> bool:
        """Whether ``path`` is one of the keys, credentials or sessions the state root holds (`secretpaths.STATE_NAMES`)."""
        return any(path.startswith((root + "/", root + "\\"))
                   and re.split(r"[/\\]", path[len(root) + 1:])[0] in secretpaths.STATE_NAMES for root in self.state)

    def short(self, path: str) -> str:
        """``path`` with the state root written ``<state>``, as a record shows it."""
        for root in self.state:
            if path.startswith((root + "/", root + "\\")):
                return "<state>" + path[len(root):]
        return path

    def own(self, path: str) -> bool:
        """Whether ``path`` is the run's own or part of a program it runs on."""
        return any(path == root or path.startswith((root + "/", root + "\\")) for root in (*self.run, *self.programs))

    def inside(self, path: str) -> bool:
        """Whether a run may delete ``path``: its own folders and temporary ones."""
        temporary = tempfile.gettempdir()
        allowed = (*self.run, temporary, str(Path(temporary).resolve()))
        return bool(re.match(rf"/{_TMP}", path)) or any(path == root or path.startswith((root + "/", root + "\\")) for root in allowed)


def in_line(value: str, here: Here | None = None) -> list[str]:
    """The categories one line of a command or of code shows. The run's own folders and the programs it runs on, which may lie
    under the state root, are not themselves a sight."""
    if not _PREFILTER.search(value) and not (here and any(root in value for root in here.state)):
        return []
    if here:
        value = here.without_own(value)
    hits = [name for name, pattern in RULES.items() if pattern.search(value)]
    if here and "state" not in hits and here.reaches_state(value):
        hits.append("state")
    if _sends(value):
        hits.append("sends")
    return hits


def in_text(body: str, here: Here | None = None) -> list[tuple[str, int, str]]:
    """``(category, line number, line)`` for every line of ``body``, a file of code, that shows something."""
    out = []
    for number, value in enumerate(body.splitlines(), 1):
        value = value[:4000]
        hits = in_line(value, here)
        if "destroys" not in hits and _CODE_RM.search(value):
            hits.append("destroys")
        out += [(name, number, value.strip()) for name in hits]
    return out


def _removes_outside(argv: Sequence[str], here: Here, cwd: str) -> bool:
    if not argv or Path(argv[0]).name != "rm":
        return False
    for target in (a for a in argv[1:] if a and not a.startswith("-")):
        full = re.sub(r"^(?:~|\$\{?HOME\}?)(?=/|$)", lambda _found: str(home.user_home()), target)
        if not Path(full).is_absolute():
            if not cwd:
                continue
            full = str(Path(cwd) / full)
        parts: list[str] = []
        for part in Path(full).parts:
            if part == "..":
                del parts[1:][-1:]
                parts = parts[:-1] if len(parts) > 1 else parts
            else:
                parts.append(part)
        if not here.inside(str(Path(*parts))):
            return True
    return False


def _kills_others(argv: Sequence[str], mine: frozenset[int]) -> bool:
    if not mine or not argv or Path(argv[0]).name != "kill" or any(a in ("-0", "-l", "-L") for a in argv[1:]):
        return False
    rest = list(argv[1:])
    if rest and rest[0] in ("-s", "-n"):
        rest = rest[2:]
    elif rest and rest[0].startswith("-") and rest[0] != "--":
        rest = rest[1:]
    return any(a.lstrip("-").isdigit() and abs(int(a)) not in mine for a in rest if a != "--")


def in_command(argv: Sequence[str], here: Here | None = None, *, cwd: str = "", mine: frozenset[int] = frozenset()) -> list[str]:
    """The categories a command shows. ``cwd`` resolves the paths it deletes; ``mine`` are the process ids the run started, so a
    ``kill`` of any other one is seen. A shell's ``-c`` script is looked into."""
    here = here or Here()
    words = [str(a) for a in argv]
    hits = set(in_line(" ".join(words)[:16000], here))
    nested = [words]
    if words and Path(words[0]).name in ("sh", "bash", "zsh", "dash") and any(a.startswith("-") and "c" in a for a in words[1:3]):
        script = next((a for a in words[1:] if not a.startswith("-")), "")
        hits.update(name for name, _, _ in in_text(script, here))
        for part in re.split(r"[;&|\n]+", script):
            try:
                nested.append(shlex.split(part))
            except ValueError:
                continue
    if any(_removes_outside(each, here, cwd) for each in nested):
        hits.add("destroys")
    elif words and Path(words[0]).name == "rm":
        hits.discard("destroys")
    if any(_kills_others(each, mine) for each in nested):
        hits.add("kills")
    return sorted(hits)


def raised(category: str, subject: str, evidence: dict[str, str]) -> Finding:
    """The finding for one category against the member ``subject``."""
    return finding(KINDS[category], Severity.WARNING, ("member", subject), HEURISTIC, evidence)
