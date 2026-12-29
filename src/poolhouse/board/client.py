"""The node's local API: length-prefixed JSON over a Unix socket or a Windows pipe (docs/node.md, "Local API")."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from poolhouse import errors, node_health, node_launch
from poolhouse.node_health import MAX_FRAME, Refused, exchange, request_body, result_of

__all__ = ["Client", "Conflict", "Denied", "Invalid", "NodeError", "Quota"]



class NodeError(errors.Error):
    """The node refused a request; ``code`` is its word for why."""

    def __init__(self, code: str, message: str, grant: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.grant = grant
        """What a person's key would sign to allow the request (``action``, ``resource``, ``board``, ``name``, ``device``), when a missing grant is why it was refused."""


class Denied(NodeError, errors.Denied):
    """The caller may not do that."""


class Invalid(NodeError):
    """The request is malformed or names something that is not there."""


class Quota(NodeError):
    """Something past what the node keeps."""


class Conflict(Denied, errors.Conflict):
    """Another session holds what a claim asked for."""


def _error(refused: Refused) -> NodeError:
    kind = {"denied": Denied, "invalid": Invalid, "quota": Quota}.get(refused.code, NodeError)
    return kind(refused.code, str(refused), refused.grant)


class Client:
    """One node, reached on its socket; the node is started first when the socket is dead."""

    def __init__(self, state: Path | None = None, *, person: Callable[[str, dict[str, Any]], str] | None = None,
                 autostart: bool = True, timeout: float = 660.0) -> None:
        self.state = state or node_health.default_state()
        self.person = person
        self.autostart = autostart
        self.timeout = timeout
        """For a client a person is running: asked with the token and what a refusal named, it returns the token to send the request again
        with once the person's key allowed it (an empty string when it did not)."""

    def call(self, method: str, board: str = "", token: str = "", /, **params: Any) -> Any:
        """Send one request and return its result; a refusal raises `NodeError`. A refusal for want of a grant is tried
        once more, with the token `person` returns, when it allowed it. A method's own ``board`` (`board_share`) is a param."""
        try:
            return self._send(method, board, token, params)
        except Denied as err:
            again = self.person(token, err.grant) if self.person is not None and token and err.grant else ""
            if not again:
                raise
            return self._send(method, board, again, params)

    def _send(self, method: str, board: str, token: str, params: dict[str, Any]) -> Any:
        if self.autostart:
            node_launch.ensure_node(self.state)
        body = request_body(method, params, board=board, token=token)
        if len(body) > MAX_FRAME:
            raise Quota("quota", "the request is larger than a frame may be")
        try:
            return result_of(exchange(self.state, body, self.timeout))
        except Refused as why:
            raise _error(why) from None
