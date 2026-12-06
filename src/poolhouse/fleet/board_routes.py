"""Local human controls for the board."""

import re
from pathlib import Path

from . import setup_context
from .extension_routes import load
from .html_preview import UNAVAILABLE, snapshot
from .project_source import ProjectError
from .projects import AppFolder, own_worktree
from .session import parse_cookie


class BoardRoutes:
    def route(self) -> bool:
        match = re.fullmatch(r"/ui/projects/([a-f0-9]{32})/(board/[a-z]+|tasks|preview)", self.path)
        if match is None:
            return super().route()
        projects = getattr(self.ui, "projects", None)
        if projects is None:
            self.send(501, {"error": "project registry unavailable"})
            return True
        if (self.client_ip not in {"127.0.0.1", "::1"} or not self.ui.credentialed(self.cookie)
                or not self.ui.host_ok(self.host_header)):
            self.send(403, {"error": "board controls require a signed-in local person"})
            return True
        try:
            if self.method == "POST" and (
                    self.header("Origin") not in {f"http://{self.host_header}", f"https://{self.host_header}"}
                    or self.header("Sec-Fetch-Site", "same-origin") != "same-origin"):
                self.send(403, {"error": "board changes come from this page"})
                return True
            project = projects.get(match[1])

            def joinable():
                """The folder the node may take if the person joins it now, else why it may not."""
                try:
                    return projects.joinable(match[1]), ""
                except ProjectError as exc:
                    return None, str(exc)

            try:
                folder = AppFolder(Path(project.root), own_worktree(Path(project.root)), joinable)
            except ProjectError as exc:
                self.send(403, {"error": str(exc)})
                return True
            if match[2] == "preview":
                if self.method != "GET":
                    self.send(405, {"error": "GET required"})
                    return True
                context = setup_context.bind(self)
                try:
                    stamp = Path(project.root).stat()
                    verified = projects.resolve_coding_project(match[1], current=context.current)
                    result = snapshot(Path(verified.root), (stamp.st_dev, stamp.st_ino), output=self.asked("output", "root"), known=self.asked("known"))
                except (FileNotFoundError, NotADirectoryError):   # the folder was moved or removed since it was registered
                    self.send(200, UNAVAILABLE, {"Cache-Control": "no-store"})
                    return True
                if context.current() is not True:
                    raise PermissionError("Project access changed")
                self.send(200, result, {"Cache-Control": "no-store"})
                return True
            if match[2] == "tasks":
                return load("tasks")(self, prefix=self.path, app=folder, project={"key": match[1], "name": project.name})
            opened = self.ui.sessions.get(parse_cookie(self.cookie))
            return load("board")(self, app=folder, prefix=f"/ui/projects/{match[1]}/board/",
                                      audit=lambda name: self.ui.record("person.connect", actor=name, project=match[1],
                                                                        origin=getattr(opened, "origin", "")))
        except (PermissionError, ValueError, TypeError, KeyError) as exc:
            self.send(409, {"error": str(exc)})
        return True
