"""What an operator can do, and over which tool (``docs/work/M13-15.md`` decision 7). Pure, no I/O.

One line of :data:`LINES` for each capability: a command with its subcommand, each of its options,
a route with its method, and each action behind the console's catch-all routes. It names the tools
that do it, or says that nobody does it over MCP: one of the :data:`EXCEPTIONS`, or something that
is no action of an operator. ``tests/operations/test_operator_parity.py`` finds the capabilities by
itself and holds them against this table, so what is added later without a line is red. The same
table as prose, with the reasons, is ``docs/work/M13-plan.md``, "Every command, action and tool".

The table is also the bound of the door ``mcp``: :func:`served_routes` are the only routes and
actions that the operator app answers there (``brain.operations.operator_door``), and a tool without
a kind, or without a line, is not served (:func:`served_tools`). The two are not the same: a tool
can do what a line names without a call to its route, by a request that is stored for a person or
for the worker (:attr:`Use.by_request`). That opens the route which stores it, on a line of its own,
and never the one that it asks for.

This module names commands and rights and reaches nothing: it is exempt from the words that
``tests/operations/test_operations_sql.py`` refuses, and imports only what that test allows.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from brain.operations.operator_tool_kinds_policy import (
    DIRECT,
    EXCEPTIONS,
    KINDS,
    PERSON,
    READ,
    Line,
    Use,
)

__all__ = [
    "ACTION",
    "DIRECT",
    "EXCEPTIONS",
    "JSON_OPTION",
    "KINDS",
    "LINES",
    "PERSON",
    "READ",
    "READING",
    "READ_API",
    "ROUTE",
    "Line",
    "Use",
    "served_routes",
    "served_tools",
]


def _by(tool: str, *arguments: str) -> Line:
    return Line((Use(tool, arguments),))


def _confirmed(tool: str, *arguments: str) -> Line:
    """Done over ``tool`` by a request that a person confirms."""
    return Line((Use(tool, arguments, by_request=True),))


def _never(exception: int) -> Line:
    return Line(exception=exception)


_NO_ACTION: Final = Line(no_action=True)
_SOURCE_FILE: Final = ("name", "connector_type", "settings", "schedule", "reconcile_schedule")
_EDIT: Final = Line((Use("edit_source"), Use("edit_source", by_request=True)))
"""At once while no person has confirmed the settings, and for the schedules alone; every other
edit is a request that a person confirms."""
_SET_UP: Final = Use("set_up_source", ("steps",), by_request=True)
_TEST: Final = (Use("test_source", by_request=True), _SET_UP)
_STEP: Final = Line((_SET_UP,))
_CHANGE: Final = _by("change_operator", "name")
_ROLES: Final = "brain.operations.database_roles "
_REVISIONS: Final = "brain.operations.revisions "
_IDENTITY: Final = "brain.operations.service_identity "
_SET_SOURCES: Final = "set_identity_sources"
_SET_PRINCIPALS: Final = "set_identity_principals"

ROUTE: Final = "operator app: "
ACTION: Final = "console action: "
READ_API: Final = "read API: "

_ROUTES: Final[Mapping[str, Line]] = {
    ROUTE + "GET /api/sources": _by("list_sources"),
    ROUTE + "GET /api/sources/{source_id:operator_rest}": _by("get_source", "source"),
    ROUTE + "GET /metrics": _by("get_metrics"),
    ROUTE + "GET /api/gaps": _by("list_gaps"),
    ROUTE + "GET /api/collections": _by("list_collections"),
    ROUTE + "GET /api/collection": _by("get_collection"),
    ROUTE + "GET /api/operator": _by("get_operator"),
    ROUTE + "GET /api/database-roles": _by("check_database_roles"),
    ROUTE + "GET /api/stalls": _by("list_stalls"),
    ROUTE + "POST /api/sources": _by("add_source"),
    ROUTE + "GET /api/requests": _by("list_requests"),
    ROUTE + "GET /api/requests/{number:operator_rest}": _by("get_request", "number"),
    ROUTE + "POST /api/requests": _by("test_source"),
    ROUTE + "GET /api/identities": _by("list_service_identities"),
    ROUTE + "GET /api/identity": _by("get_service_identity", "name"),
    ROUTE + "POST /api/identity/disable": _by("disable_service_identity", "name"),
    ROUTE + "PUT /api/identity/sources": _by(_SET_SOURCES, "name", "sources"),
    ROUTE + "PUT /api/identity/principals": _by(_SET_PRINCIPALS, "name", "principals"),
    ROUTE + "POST /api/requests/{number:operator_rest}/withdraw": _by("withdraw_request", "number"),
    ROUTE + "POST /api/requests/{number:operator_rest}/confirm": _never(1),
    ROUTE + "POST /api/requests/{number:operator_rest}/reject": _never(1),
    ROUTE + "POST /api/requests/{number:operator_rest}": _NO_ACTION,  # what is none: a 404
    ROUTE + "GET /": _NO_ACTION,
    ROUTE + "GET /static/{name:operator_rest}": _NO_ACTION,
    ROUTE + "GET /healthz": _NO_ACTION,
    ROUTE + "POST /mcp": _NO_ACTION,
    ACTION + "add": _by("add_source"),
    ACTION + "check": _by("check_source"),
    ACTION + "edit": _EDIT,
    ACTION + "credential": _STEP,
    ACTION + "approve": _STEP,
    ACTION + "test": Line(_TEST),
    ACTION + "enable": _STEP,
    ACTION + "unapprove": _by("unapprove_source", "source"),
    ACTION + "disable": _by("disable_source", "source"),
    ACTION + "sync": _by("sync_source", "source"),
    ACTION + "remove": Line((Use("remove_source", by_request=True),)),
    READ_API + "GET /healthz": _NO_ACTION,
    READ_API + "GET /readyz": _NO_ACTION,
}

READING: Final[Mapping[str, str]] = MappingProxyType(
    {
        READ_API + "GET /search": "search",
        READ_API + "GET /read/{asset_id}": "read",
        READ_API + "GET /related/{asset_id}": "related",
    }
)
"""The routes that the reading MCP server (``brain.mcp``) has a tool for: content, for callers."""

_COMMANDS: Final[Mapping[str, Line]] = {
    "brain.worker.onboard check": _by("check_source"),
    "brain.worker.onboard check FILE": _by("check_source", *_SOURCE_FILE),
    "brain.worker.onboard add": _by("add_source"),
    "brain.worker.onboard add FILE": _by("add_source", *_SOURCE_FILE),
    "brain.worker.onboard update": _EDIT,
    "brain.worker.onboard update NAME": _by("edit_source", "source"),
    "brain.worker.onboard update FILE": _by("edit_source", *_SOURCE_FILE[2:]),
    "brain.worker.onboard show": _by("get_source"),
    "brain.worker.onboard show NAME": _by("get_source", "source"),
    "brain.worker.onboard bind": _STEP,
    "brain.worker.onboard bind NAME": _by("set_up_source", "source"),
    "brain.worker.onboard bind --digest": _by("set_up_source", "expected_digest"),
    "brain.worker.onboard bind --secret": _STEP,
    "brain.worker.onboard bind --source-state": _STEP,
    "brain.worker.onboard unbind": _by("unapprove_source"),
    "brain.worker.onboard unbind NAME": _by("unapprove_source", "source"),
    "brain.worker.onboard dry-run": Line(_TEST),
    "brain.worker.onboard dry-run NAME": _by("test_source", "source"),
    "brain.worker.onboard dry-run --digest": _by("set_up_source", "expected_digest"),
    "brain.worker.onboard dry-run --sample": _by("test_source", "sample"),
    "brain.worker.onboard dry-run --timeout": _by("test_source", "timeout_seconds"),
    "brain.worker.onboard enable": _STEP,
    "brain.worker.onboard enable NAME": _by("set_up_source", "source"),
    "brain.worker.onboard enable --digest": _by("set_up_source", "expected_digest"),
    "brain.worker.onboard disable": _by("disable_source"),
    "brain.worker.onboard disable NAME": _by("disable_source", "source"),
    "brain.operations.onboard": _NO_ACTION,  # it does nothing, says so and ends with 2 (M13-35)
    "brain.operations.gaps": _by("list_gaps"),
    "brain.operations.gaps SOURCE": _by("list_gaps", "source"),
    "brain.operations.gaps --only-gaps": _by("list_gaps", "only_gaps"),
    "brain.operations.gaps --timeout-seconds": _by("list_gaps", "timeout_seconds"),
    "brain.operations.retire list": _by("list_collections"),
    "brain.operations.retire list SOURCE": _by("list_collections", "source"),
    "brain.operations.retire list --after": _by("list_collections", "after"),
    "brain.operations.retire list --limit": _by("list_collections", "limit"),
    "brain.operations.retire show": _by("get_collection"),
    "brain.operations.retire show SOURCE": _by("get_collection", "source"),
    "brain.operations.retire show COLLECTION": _by("get_collection", "collection"),
    **{
        f"brain.operations.retire {command}{option}": _by(tool, *arguments)
        for command, tool in (
            ("retire", "retire_collection"),
            ("reinstate", "reinstate_collection"),
        )
        for option, arguments in (
            ("", ()),
            (" SOURCE", ("source",)),
            (" COLLECTION", ("collection",)),
        )
    },
    "brain.operations.operator_identity show": _by("get_operator"),
    "brain.operations.operator_identity show NAME": _by("get_operator", "name"),
    "brain.operations.operator_identity add": _by("change_operator", "action"),
    "brain.operations.operator_identity add NAME": _CHANGE,
    "brain.operations.operator_identity enable": _by("change_operator", "action"),
    "brain.operations.operator_identity enable NAME": _CHANGE,
    "brain.operations.operator_identity disable": Line(
        _by("change_operator", "action").uses, exception=2
    ),
    "brain.operations.operator_identity disable NAME": Line(_CHANGE.uses, exception=2),
    _IDENTITY + "list": _by("list_service_identities"),
    _IDENTITY + "show": _by("get_service_identity"),
    _IDENTITY + "show NAME": _by("get_service_identity", "name"),
    _IDENTITY + "add": _by("change_service_identity", "action"),
    _IDENTITY + "add NAME": _by("change_service_identity", "name"),
    _IDENTITY + "enable": _by("change_service_identity", "action"),
    _IDENTITY + "enable NAME": _by("change_service_identity", "name"),
    _IDENTITY + "enable --expected": _by("change_service_identity", "expected_digest"),
    _IDENTITY + "disable": _by("disable_service_identity"),
    _IDENTITY + "disable NAME": _by("disable_service_identity", "name"),
    _IDENTITY + "set-sources": _by(_SET_SOURCES),
    _IDENTITY + "set-sources NAME": _by(_SET_SOURCES, "name"),
    _IDENTITY + "set-sources --source": _by(_SET_SOURCES, "sources"),
    _IDENTITY + "set-principals": _by(_SET_PRINCIPALS),
    _IDENTITY + "set-principals NAME": _by(_SET_PRINCIPALS, "name"),
    _IDENTITY + "set-principals --principal": _by(_SET_PRINCIPALS, "principals"),
    _ROLES + "check": _by("check_database_roles"),
    _ROLES + "check --prefix": _by("check_database_roles", "prefix"),
    _ROLES + "apply": _never(3),
    _ROLES + "apply --prefix": _never(3),
    "brain.operations.decisions save": _never(6),
    "brain.operations.decisions compare": _never(6),
    "brain.operations.decisions compare FILE": _never(6),
    "brain.operations.decisions sources-off": _never(6),
    "brain.worker.reindex": _by("reindex_source"),
    "brain.worker.reindex --source": _by("reindex_source", "source"),
    "brain.worker.rebuild_index check": _by("check_index"),
    "brain.worker.rebuild_index rebuild": _confirmed("rebuild_index"),
    "brain.worker.rebuild_index rebuild --lock-wait-seconds": _confirmed(
        "rebuild_index", "lock_wait_seconds"
    ),
    "brain.worker.rebuild_index rebuild --grace-seconds": _confirmed(
        "rebuild_index", "grace_seconds"
    ),
    "brain.operations.purge": _confirmed("purge"),
    "brain.operations.purge --dry-run": _by("count_purge"),
    _REVISIONS + "count": _by("count_revisions"),
    _REVISIONS + "count --source": _by("count_revisions", "source"),
    _REVISIONS + "count --item": _by("count_revisions", "item"),
    _REVISIONS + "remove": _confirmed("remove_revisions"),
    _REVISIONS + "remove --source": _confirmed("remove_revisions", "source"),
    _REVISIONS + "remove --item": _confirmed("remove_revisions", "item"),
    _REVISIONS + "remove --revision": _confirmed("remove_revisions", "revisions"),
    _REVISIONS + "remove --all-earlier": _confirmed("remove_revisions", "revisions"),
    _REVISIONS + "remove --expected": _confirmed("remove_revisions", "expected_digest"),
    "brain.core.content_check": _confirmed("repair_content_store"),
    "brain.core.content_check --dry-run": _by("check_content_store"),
    "brain.core.content_check --allow-missing": _confirmed("repair_content_store", "allow_missing"),
    "brain.core.content_check --allow-unknown": _confirmed("repair_content_store", "allow_unknown"),
    "brain.core.s3_content_store": _by("ensure_bucket"),
    "brain.core.migrate upgrade": _never(3),
    "brain.core.migrate upgrade --dir": _never(3),
    "brain.evaluation.embedding_main": _never(4),
    "brain.evaluation": _never(4),
    "brain.api": _never(5),
    "brain.mcp": _never(5),
    "brain.operations": _never(5),
    "brain.operations.request_runner": _never(5),
    "brain.worker": _never(5),
    "brain.worker.console": _never(5),
    "brain.extraction.docling_child": _NO_ACTION,
    "brain.extraction.office_service": _never(5),
}

LINES: Final[Mapping[str, Line]] = MappingProxyType({**_ROUTES, **_COMMANDS})
JSON_OPTION: Final = " --json"
"""The option of a command that has no line of its own: every answer over MCP is JSON."""


def _served(line: Line) -> list[Use]:
    return [use for use in line.uses if use.tool in KINDS]


def served_tools() -> frozenset[str]:
    """The tools that a line names and that have a kind. No other is served."""
    return frozenset(use.tool for line in LINES.values() for use in _served(line))


def served_routes() -> frozenset[str]:
    """The routes and actions that such a tool calls: all that the door ``mcp`` answers. What a
    tool only asks for by a request is not among them."""
    return frozenset(
        name for name, line in _ROUTES.items() if any(not use.by_request for use in _served(line))
    )
