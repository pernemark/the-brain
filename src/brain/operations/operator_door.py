"""What the operator app answers a tool of the operator MCP server (``docs/work/M13-15.md``
decision 3).

A tool call is a request to the app inside the process, through the door ``mcp``. Only the routes
and actions that the table of the tools serves are answered there. The app asks :func:`served` for
every such request before anything else sees it, so a mistake in the path of a tool, or a tool that
is served too early, is a 403 and never a write.

What a request means is found by the app's own routes, and behind the console's catch-all routes by
the function that the route itself uses, so the two cannot disagree. Whatever is in doubt, a route
without a name in the table or a path that names nothing included, is not served.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Final

from starlette.routing import BaseRoute, Match
from starlette.types import Scope

from brain.operations.console_routes import SOURCE_REST
from brain.operations.console_write_routes import target_of
from brain.operations.operator_tools_policy import ACTION, ROUTE, served_routes

_SERVED: Final = served_routes()


def _named(route: BaseRoute, method: str, found: Mapping[str, Any]) -> str:
    """The line of the table for a request that ``route`` answers."""
    path = str(getattr(route, "path", ""))
    if path == SOURCE_REST and method != "GET":
        rest = found.get("path_params", {}).get("source_id", "")
        return ACTION + target_of(method, rest).action
    return f"{ROUTE}{method} {path}"


def served(routes: Iterable[BaseRoute], scope: Scope) -> bool:
    """True when a request through the door ``mcp`` may go on to the route that answers it."""
    for route in routes:
        match, found = route.matches(scope)
        if match is Match.FULL:
            return _named(route, scope["method"], found) in _SERVED
    return False
