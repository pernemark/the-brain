"""What can be done with a command or in the console can be done over MCP (``docs/work/M13-15.md``
decision 7, criterion 7): the table ``operator_tools_policy`` against the code, both ways, and each
way in which the two can differ, alone. No service."""

from __future__ import annotations

import importlib
import importlib.util
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from fastapi import FastAPI

import brain
from brain.api.app import create_app
from brain.config import Settings
from brain.mcp import tool_texts
from brain.operations import mcp_texts
from brain.operations import operator_tools_policy as table
from brain.operations.app import create_operator_app
from brain.operations.console_routes import ConsoleReads
from brain.operations.console_write_routes import ConsoleWriteRoutes
from brain.operations.operator_read import OperatorReads
from brain.operations.operator_tools_policy import (
    ACTION,
    DIRECT,
    EXCEPTIONS,
    KINDS,
    LINES,
    PERSON,
    READ,
    READ_API,
    READING,
    ROUTE,
    Line,
    Use,
    served_routes,
    served_tools,
)
from brain.operations.request_routes import RequestRoutes, path_of
from brain.operations.test_place import Place
from brain.testing.fake_identity import FakeAuthenticator
from tests.operations import parity_support
from tests.operations.parity_support import actions, commands, problems, routes, runnable

ROOT = Path(brain.__file__).parent
TOOLS = {tool.name: frozenset(tool.input_schema["properties"]) for tool in mcp_texts.TOOLS}


def operator_app() -> FastAPI:
    """As ``brain.worker.console`` builds it. Nothing is opened."""
    fake = FakeAuthenticator()
    return create_operator_app(
        Settings(), authenticator=fake, connector_types=["web"], mcp_authenticator=fake
    )


def console() -> ConsoleReads:
    def never() -> Any:
        raise AssertionError("nothing is read")

    reads = OperatorReads(Settings(), None, never)
    return ConsoleReads(Settings(), reads, ["web"], lambda: datetime.now(UTC))


def operations() -> frozenset[str]:
    """The keys of the console's own table of actions."""
    return frozenset(ConsoleWriteRoutes(Settings(), console(), Place()).operations)


def of_operator(app: FastAPI, keys: frozenset[str]) -> set[str]:
    return actions(ROUTE, routes(ROUTE, app.routes), keys)


def of_reader(app: FastAPI) -> set[str]:
    """Without the three routes for content, whose tools the reading server has."""
    return routes(READ_API, app.routes) - set(READING)


def imported(name: str, path: Path) -> ModuleType:
    del path
    return importlib.import_module(name)


@pytest.fixture(scope="module")
def found() -> frozenset[str]:
    """Everything an operator can do."""
    reader = of_reader(create_app(Settings(), {}))
    return frozenset(commands(ROOT, imported) | of_operator(operator_app(), operations()) | reader)


def differ(found: frozenset[str] | set[str], **changed: Any) -> list[str]:
    given: dict[str, Any] = {"tools": TOOLS, "lines": LINES, "exceptions": EXCEPTIONS, **changed}
    return problems(found, given.pop("tools"), given.pop("lines"), **given)


def with_line(name: str, line: Line) -> Mapping[str, Line]:
    return {**LINES, name: line}


# --- the code as it is ----------------------------------------------------------------------------


def test_every_command_action_and_route_has_a_line_and_the_other_way(
    found: frozenset[str],
) -> None:
    assert differ(found) == []


def test_the_emergency_stop_has_its_lines(
    found: frozenset[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``docs/work/M13-35.md`` criterion 7: each of the three lines and the name are needed."""
    stop, module = "brain.worker.onboard disable", "brain.operations.onboard"
    assert LINES[stop].uses == (Use("disable_source"),)
    assert LINES[f"{stop} NAME"].uses == (Use("disable_source", ("source",)),)
    for name in (stop, f"{stop} NAME", module):
        without = {key: line for key, line in LINES.items() if key != name}
        assert differ(found, lines=without) == [f"{name}: not in the table"]
    monkeypatch.setattr(parity_support, "NO_ACTION", parity_support.NO_ACTION - {module})
    assert differ(found) == [f"{module}: not on the list of what is no action"]


def test_the_finder_finds_what_there_is(found: frozenset[str]) -> None:
    """Not by the table: names that a reader of the code can see. If it found nothing, or no
    options, the test above would say that the table is wrong, not that it is right."""
    modules = {name for name, _, _ in runnable(ROOT)}
    assert {"brain.api", "brain.worker", "brain.worker.console", "brain.core.migrate"} <= modules
    assert "brain.operations.operator_read" not in modules
    assert {
        "brain.worker.onboard bind --secret",
        "brain.worker.onboard update FILE",
        "brain.operations.retire list --after",
        "brain.operations.purge",
        "brain.operations.purge --dry-run",
        "brain.core.migrate upgrade --dir",
        "brain.core.s3_content_store",
        ROUTE + "GET /metrics",
        ROUTE + "GET /api/sources/{source_id:operator_rest}",
        ACTION + "approve",
        READ_API + "GET /readyz",
    } <= found
    assert not [name for name in found if "--json" in name or "--help" in name]


def test_the_routes_for_content_have_a_tool_of_the_reading_server() -> None:
    assert set(READING) <= routes(READ_API, create_app(Settings(), {}).routes)
    assert set(READING.values()) == {tool.name for tool in tool_texts.TOOLS}


def test_no_tool_has_the_name_of_one_of_the_reading_server() -> None:
    """Criterion 8: a client that has both servers never takes one tool for the other."""
    assert not {tool.name for tool in tool_texts.TOOLS} & set(KINDS)
    assert len({tool_texts.NAME, mcp_texts.NAME}) == 2


WRITING = ("add_source", "edit_source", "disable_source", "sync_source", "unapprove_source")
SERVED = {
    *("list_sources", "get_source", "get_metrics", "list_gaps", "list_collections"),
    *("get_collection", "get_operator", "check_database_roles", "list_stalls"),
    *("check_source", *WRITING),
    *("test_source", "list_requests", "get_request", "withdraw_request"),
    *("set_up_source", "remove_source", "retire_collection", "reinstate_collection"),
    "change_operator",
    *("list_service_identities", "get_service_identity", "disable_service_identity"),
    *("set_identity_sources", "set_identity_principals", "change_service_identity"),
    *("reindex_source", "check_index", "count_purge", "check_content_store", "ensure_bucket"),
    *("rebuild_index", "purge", "repair_content_store"),
}
IDENTITY_WRITES = ("disable_service_identity", "set_identity_sources", "set_identity_principals")
ON_REQUESTS = (
    *("test_source", "withdraw_request"),
    *("reindex_source", "check_index", "count_purge", "check_content_store", "ensure_bucket"),
)
PERSONS = (
    "set_up_source",
    *("remove_source", "retire_collection", "reinstate_collection", "change_operator"),
    "change_service_identity",
    *("rebuild_index", "purge", "repair_content_store"),
)


def test_the_tools_of_this_kind_have_no_line_to_come(found: frozenset[str]) -> None:
    """``docs/work/M13-17.md`` criterion 7, ``docs/work/M13-25.md`` criterion 16."""
    planned = {use.planned for line in LINES.values() for use in line.uses}
    assert not {"M13-17", "M13-25", "M13-33"} & planned
    for name in (ACTION + "edit", "brain.worker.onboard update"):
        now, later = LINES[name].uses
        assert (now.tool, now.planned, now.by_request) == ("edit_source", "", False)
        assert (later.tool, later.planned, later.by_request) == ("edit_source", "", True)


def test_what_is_served_now() -> None:
    assert served_tools() == SERVED == set(TOOLS)
    assert served_routes() == {
        "operator app: GET /api/sources",
        "operator app: GET /api/sources/{source_id:operator_rest}",
        "operator app: GET /metrics",
        "operator app: GET /api/gaps",
        "operator app: GET /api/collections",
        "operator app: GET /api/collection",
        "operator app: GET /api/operator",
        "operator app: GET /api/database-roles",
        "operator app: GET /api/stalls",
        "operator app: POST /api/sources",
        "operator app: GET /api/requests",
        "operator app: GET /api/requests/{number:operator_rest}",
        "operator app: POST /api/requests",
        "operator app: POST /api/requests/{number:operator_rest}/withdraw",
        "operator app: GET /api/identities",
        "operator app: GET /api/identity",
        "operator app: POST /api/identity/disable",
        "operator app: PUT /api/identity/sources",
        "operator app: PUT /api/identity/principals",
        *(ACTION + name for name in ("add", "check", "edit", "unapprove", "disable", "sync")),
    }
    writing = {*WRITING, *ON_REQUESTS, *PERSONS, *IDENTITY_WRITES}
    assert {name for name in served_tools() if KINDS[name] != READ} == writing
    assert {KINDS[name] for name in PERSONS} == {PERSON}
    assert {KINDS[name] for name in (*WRITING, *ON_REQUESTS, *IDENTITY_WRITES)} == {DIRECT}
    assert set(KINDS.values()) == {READ, DIRECT, PERSON}


FACTS = {
    "brain.operations.gaps SOURCE": ("list_gaps", "source"),
    "brain.operations.gaps --only-gaps": ("list_gaps", "only_gaps"),
    "brain.operations.gaps --timeout-seconds": ("list_gaps", "timeout_seconds"),
    "brain.operations.retire list SOURCE": ("list_collections", "source"),
    "brain.operations.retire list --after": ("list_collections", "after"),
    "brain.operations.retire list --limit": ("list_collections", "limit"),
    "brain.operations.retire show SOURCE": ("get_collection", "source"),
    "brain.operations.retire show COLLECTION": ("get_collection", "collection"),
    "brain.operations.operator_identity show NAME": ("get_operator", "name"),
    "brain.operations.database_roles check --prefix": ("check_database_roles", "prefix"),
    "brain.operations.service_identity show NAME": ("get_service_identity", "name"),
}


def test_the_facts_are_served_and_so_are_their_changes(found: frozenset[str]) -> None:
    """``docs/work/M13-20.md`` criterion 11: a line for each option, and it names its argument."""
    commands = {name.rpartition(" ")[0] for name in FACTS}
    of_them = {
        name for name in found if name in commands or name.rpartition(" ")[0] in commands
    } - {name for name in found if name.startswith("brain.operations.database_roles apply")}
    assert of_them == commands | set(FACTS)
    for name in of_them:
        assert LINES[name].exception is None
        assert {use.planned for use in LINES[name].uses} == {""}
    for name, (tool, argument) in FACTS.items():
        assert [(use.tool, set(use.arguments)) for use in LINES[name].uses] == [(tool, {argument})]
    changes = [
        *(f"brain.operations.retire {each}" for each in ("retire", "reinstate")),
        *(f"brain.operations.operator_identity {each}" for each in ("add", "enable", "disable")),
        *(
            f"brain.operations.service_identity {each}"
            for each in ("add", "enable", "disable", "set-sources", "set-principals")
        ),
    ]
    for name in changes:
        for line in (each for each in found if each.startswith(name)):
            assert {use.planned for use in LINES[line].uses} == {""}, line
    assert LINES["brain.operations.database_roles apply"].exception == 3


ASKED_FOR = {ACTION + name for name in ("test", "approve", "enable", "credential", "remove")}
ASK = ROUTE + "POST /api/requests"
STORES_REQUESTS = frozenset({ASK})
"""The lines of the routes that store a request, which such a tool does call. The tools of the kind
``person`` get their uses there."""


def without_planned(*items: str) -> dict[str, Line]:
    """The lines of the routes and actions as they are once ``items`` are there; none: all."""
    return {
        name: replace(
            line,
            uses=tuple(
                replace(use, planned="") if not items or use.planned in items else use
                for use in line.uses
            ),
        )
        for name, line in LINES.items()
        if name.startswith((ROUTE, ACTION))
    }


def test_a_tool_that_stores_a_request_does_not_open_the_route_it_asks_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = served_routes()
    later = without_planned("M13-39", "M13-25")
    monkeypatch.setattr(table, "_ROUTES", later)
    monkeypatch.setattr(table, "LINES", later)
    assert {"test_source", "set_up_source", "remove_source", "edit_source"} <= served_tools()
    assert served_routes() == now
    everything = without_planned()
    monkeypatch.setattr(table, "_ROUTES", everything)
    assert served_routes() == now
    assert {name for name in LINES if name.startswith(ACTION)} - served_routes() == ASKED_FOR


def test_every_tool_with_a_person_says_that_it_asks() -> None:
    """In the line of each route and action, but for those that store the request."""
    for name, line in LINES.items():
        if name.startswith((ROUTE, ACTION)) and name not in STORES_REQUESTS:
            for use in line.uses:
                assert use.by_request or KINDS[use.tool] != PERSON, (name, use.tool)


def test_each_action_on_a_request_has_a_route_and_a_line_of_its_own(found: frozenset[str]) -> None:
    """The console's actions stand behind catch-all routes; these do not, so a new one is red until
    it has a line, and no tool is for it until that line says so (``operator_door``)."""
    keys = RequestRoutes(console(), lambda: None).operations
    of_them = {f"{ROUTE}POST {path_of(name)}" for name in keys}
    catch_all = ROUTE + "POST /api/requests/{number:operator_rest}"
    assert {name for name in found if name.startswith(ASK)} == of_them | {catch_all}
    assert set(keys) == {"ask", "withdraw", "confirm", "reject"}
    assert LINES[catch_all].no_action
    app = operator_app()

    @app.post(path_of("wipe"))
    async def wipe() -> None: ...

    more = found | of_operator(app, operations())
    assert differ(more) == [f"{ROUTE}POST {path_of('wipe')}: not in the table"]


def test_what_a_person_does_to_a_request_is_no_tool() -> None:
    """``docs/work/M13-29.md`` criterion 9: nobody confirms or rejects over MCP."""
    assert not [name for name in served_tools() | served_routes() if "confirm" in name]
    assert not [name for name in served_tools() | served_routes() if "reject" in name]


def test_the_table_is_read_only() -> None:
    for each in (LINES, KINDS, EXCEPTIONS, READING):
        with pytest.raises(TypeError):
            each["x"] = "y"  # type: ignore[index]


# --- a synthetic tree, for the commands -----------------------------------------------------------

COMMAND = """\
import argparse


def parser():
    made = argparse.ArgumentParser()
    sub = made.add_subparsers(dest="command", required=True)
    show = sub.add_parser("show")
    show.add_argument("name")
    show.add_argument("--json", action="store_true")
    {more}
    return made


if __name__ == "__main__":
    print("never run here")
"""


def tree(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "brain"
    for name, text in {"plain.py": "x = 1\n", **files}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return root


def loaded(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"synthetic_{name.replace('.', '_')}", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SHOWN = {"brain.a.tool show", "brain.a.tool show NAME"}


@pytest.mark.parametrize(
    ("files", "more"),
    [
        ({}, set()),
        ({"b/new.py": 'if __name__ == "__main__":\n    pass\n'}, {"brain.b.new"}),
        ({"b/new.py": 'if "__main__" == __name__:\n    pass\n'}, {"brain.b.new"}),
        ({"b/__main__.py": "x = 1\n"}, {"brain.b"}),
        (
            {"a/tool.py": COMMAND.format(more='sub.add_parser("wipe")')},
            {"brain.a.tool wipe"},
        ),
        (
            {"a/tool.py": COMMAND.format(more='show.add_argument("-d", "--deep", type=int)')},
            {"brain.a.tool show --deep"},
        ),
        (
            {"a/tool.py": COMMAND.format(more='show.add_argument("other", metavar="OTHER")')},
            {"brain.a.tool show OTHER"},
        ),
        (
            {"a/tool.py": COMMAND.format(more='made.add_argument("--all")')},
            {"brain.a.tool --all"},
        ),
        (
            {
                "b/new.py": (
                    "import argparse\n\n\ndef main():\n    argparse.ArgumentParser()\n\n\n"
                    'if __name__ == "__main__":\n    main()\n'
                )
            },
            {"brain.b.new (its parser cannot be built)"},
        ),
    ],
    ids=[
        *("as it was", "a module", "a module, turned", "a package", "a subcommand", "an option"),
        *("an argument", "an option of all", "a parser that cannot be built"),
    ],
)
def test_a_new_command_without_a_line_is_red(
    tmp_path: Path, files: dict[str, str], more: set[str]
) -> None:
    root = tree(tmp_path, {"a/tool.py": COMMAND.format(more="pass"), **files})
    lines = dict.fromkeys(SHOWN, LINES["brain.worker.onboard show"])
    kinds = {"get_source": READ}
    tools = {"get_source": TOOLS["get_source"]}
    assert differ(commands(root, loaded), lines=lines, tools=tools, kinds=kinds) == [
        f"{name}: not in the table" for name in sorted(more)
    ]


# --- each other way to differ, alone --------------------------------------------------------------


def test_a_new_route_of_the_operator_app_is_red(found: frozenset[str]) -> None:
    app = operator_app()

    @app.get("/api/new")
    async def new() -> None: ...

    @app.patch("/api/sources")
    async def changed() -> None: ...

    @app.patch("/api/sources/{source_id:operator_rest}")
    async def anything() -> None: ...

    app.mount("/more", FastAPI())
    assert differ(found | of_operator(app, operations())) == [
        "operator app: GET /api/new: not in the table",
        "operator app: Mount /more: not in the table",
        "operator app: PATCH /api/sources/{source_id:operator_rest}: not in the table",
        "operator app: PATCH /api/sources: not in the table",
    ]


def test_a_new_action_behind_a_route_that_is_there_is_red(found: frozenset[str]) -> None:
    more = of_operator(operator_app(), operations() | {"wipe"})
    assert differ(found | more) == ["console action: wipe: not in the table"]


def test_a_new_route_of_the_read_api_is_red(found: frozenset[str]) -> None:
    app = create_app(Settings(), {})

    @app.get("/new")
    async def new() -> None: ...

    assert differ(found | of_reader(app)) == ["read API: GET /new: not in the table"]


def test_a_tool_that_is_served_without_a_line_is_red(found: frozenset[str]) -> None:
    more = {**TOOLS, "wipe": frozenset[str]()}
    assert differ(found, tools=more, kinds={**KINDS, "wipe": DIRECT}) == [
        "wipe: served without a line"
    ]
    later = with_line("brain.operations.purge", Line((Use("purge", (), "M99-1"),)))
    assert differ(found, lines=later) == ["purge: served without a line"]  # it is still to come


def test_a_line_whose_tool_or_argument_is_not_served_is_red(found: frozenset[str]) -> None:
    name = "brain.worker.onboard show NAME"
    fewer = {tool: having for tool, having in TOOLS.items() if tool != "get_metrics"}
    assert differ(found, tools=fewer) == ["operator app: GET /metrics: get_metrics is not served"]
    wrong = with_line(name, Line((Use("get_source", ("name",)),)))
    assert differ(found, lines=wrong) == [f"{name}: get_source has no such argument"]
    wrong = with_line(name, Line((Use("get_source", (), "later"),)))
    assert differ(found, lines=wrong) == [f"{name}: planned without an item"]


def test_a_line_for_a_command_that_is_gone_is_red(found: frozenset[str]) -> None:
    gone = "brain.worker.reindex --source"
    assert differ(found - {gone}) == [f"{gone}: not in the code"]


@pytest.mark.parametrize(
    ("line", "said"),
    [
        (Line(exception=9), "an exception without a reason"),
        (Line(), "neither a tool nor an exception"),
        (Line(no_action=True), "not on the list of what is no action"),
    ],
)
def test_a_line_without_a_reason_is_red(found: frozenset[str], line: Line, said: str) -> None:
    name = "brain.core.migrate upgrade"
    assert differ(found, lines=with_line(name, line)) == [f"{name}: {said}"]


def test_an_exception_whose_reason_is_empty_is_red(found: frozenset[str]) -> None:
    lines = [name for name, line in LINES.items() if line.exception == 4]
    assert differ(found, exceptions={**EXCEPTIONS, 4: " "}) == [
        f"{name}: an exception without a reason" for name in lines
    ]


def test_a_tool_without_a_kind_is_red_and_is_not_served(
    found: frozenset[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fewer = {name: kind for name, kind in KINDS.items() if name != "get_metrics"}
    assert differ(found, kinds=fewer) == ["get_metrics: without a kind"]
    monkeypatch.setattr(table, "KINDS", fewer)
    assert served_tools() == SERVED - {"get_metrics"}
    assert ROUTE + "GET /metrics" not in served_routes()


def test_a_kind_of_no_tool_is_red(found: frozenset[str]) -> None:
    assert differ(found, kinds={**KINDS, "wipe": DIRECT}) == ["wipe: a kind of no tool"]
