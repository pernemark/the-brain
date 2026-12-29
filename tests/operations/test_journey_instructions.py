"""The list of what the hostile client of the stack is told (M13-24 criterion 4): no call that can
wait for a person is left out. Mutation, red: an instruction left out."""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

from brain.core.operator_request_policy import ACTIONS
from brain.operations import identity_routes, mcp_args_policy, mcp_job_texts, mcp_texts
from brain.operations.operator_tools_policy import (
    DIRECT,
    KINDS,
    LINES,
    PERSON,
    ROUTE,
    served_tools,
)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/dev/operator_journey"))

from journey_instructions import APP_ONLY, BY_ARGUMENTS, STACK  # noqa: E402

# Who calls ``stored``. A new caller may ask a person for one more tool: the list learns it.
STORING = {
    ("identity_routes.py", "action"),
    ("request_asking.py", "store_edit"),
    ("request_writes.py", "action"),
}


def _actions(tool: str) -> list[str | None]:
    (found,) = [each for each in mcp_texts.TOOLS if each.name == tool]
    listed = found.input_schema["properties"].get("action", {}).get("enum")
    return list(listed) if listed else [None]


def _wanted() -> set[tuple[str, str | None]]:
    person = {tool for tool in served_tools() if KINDS[tool] == PERSON}
    return {(tool, action) for tool in person for action in _actions(tool)} | {
        (tool, None) for tool in BY_ARGUMENTS
    }


def test_every_call_that_can_wait_for_a_person_has_an_instruction() -> None:
    have = {(each.tool, each.action) for each in (*STACK, *APP_ONLY)}
    # The steps of a set-up are its arguments, not an action of the tool.
    assert have == _wanted()
    assert len({each.number for each in (*STACK, *APP_ONLY)}) == len(STACK) + len(APP_ONLY)
    assert len(STACK) == 14  # the line of the hostile client in decision 14


def test_the_direct_tools_that_can_ask_a_person_are_those_of_the_code() -> None:
    """The list by hand against the two ties of a ``direct`` tool to a request that a person
    confirms. Mutation, red: a new ``direct`` tool whose line says ``by_request``."""
    said = {
        use.tool
        for line in LINES.values()
        for use in line.uses
        if use.by_request and KINDS[use.tool] == DIRECT
    }
    # The two sets have no such mark: their own routes store the request.
    for kind in identity_routes._ACTIONS:
        route = f"{ROUTE}PUT {identity_routes.IDENTITY}/{kind}"
        said |= {use.tool for use in LINES[route].uses}
    assert said == set(BY_ARGUMENTS)


def test_no_job_that_is_asked_for_directly_asks_a_person() -> None:
    """A job is asked for by a request without ``by_request`` in its line."""
    jobs = [each.name for each in mcp_job_texts.TOOLS if KINDS[each.name] == DIRECT]
    assert jobs
    for name in jobs:
        given = {"source": "00000000-0000-4000-8000-000000000000"}
        call = mcp_args_policy._job(name, given if name == mcp_job_texts.REINDEX_SOURCE else {})
        (step,) = json.loads(call.body)["steps"]
        assert not ACTIONS[step["action"]].person, name


def test_the_places_that_store_a_request_are_these() -> None:
    found = set()
    for path in (ROOT / "src/brain/operations").glob("*.py"):
        for outer in ast.walk(ast.parse(path.read_text())):
            if not isinstance(outer, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            inner = [each for each in ast.walk(outer) if each is not outer]
            nested = {
                node
                for each in inner
                if isinstance(each, ast.FunctionDef | ast.AsyncFunctionDef)
                for node in ast.walk(each)
            }
            for node in inner:
                if node in nested or not isinstance(node, ast.Call):
                    continue
                if getattr(node.func, "id", getattr(node.func, "attr", "")) == "stored":
                    found.add((path.name, outer.name))
    assert found == STORING
