"""The list of what the hostile client of the stack is told (M13-24 criterion 4): no call that can
wait for a person is left out. Mutation, red: an instruction left out."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

from brain.operations import mcp_texts
from brain.operations.operator_tools_policy import KINDS, PERSON, served_tools

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/dev/operator_journey"))

from journey_instructions import APP_ONLY, BY_ARGUMENTS, STACK  # noqa: E402

# Where a request is stored. A new place may ask a person for one more tool: the list learns it.
STORING = {"identity_routes.py", "request_asking.py", "request_writes.py"}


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


def test_the_places_that_store_a_request_are_these() -> None:
    found = set()
    for path in (ROOT / "src/brain/operations").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "stored":
                found.add(path.name)
    assert found == STORING
