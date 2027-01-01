"""The tools for the index, the purge and the content store, without a server
(``docs/work/M13-33.md`` decision 1): how a call becomes a request, what is refused before the app
is asked, and what the texts say. Synthetic data only."""

from __future__ import annotations

import json
from typing import Any

import pytest

from brain.operations import mcp_texts
from brain.operations.mcp_answer_calc import Refused
from brain.operations.mcp_args_policy import app_call
from brain.operations.mcp_job_texts import JOB_TOOLS
from brain.operations.operator_tools_policy import DIRECT, KINDS, PERSON, served_tools

ID = "00000000-0000-4000-8000-00000000000a"
NO_ARGUMENTS = (
    "check_index",
    "count_purge",
    "check_content_store",
    "ensure_bucket",
    "purge",
)
REPAIR = {"allow_missing": False, "allow_unknown": True}
CONFIRMED = ("rebuild_index", "purge", "repair_content_store", "remove_revisions")
COUNT = {"source": ID, "item": "docs/a.md"}
REMOVE = {**COUNT, "revisions": None, "expected_digest": "0" * 64}


def body(name: str, arguments: dict[str, Any]) -> Any:
    made = app_call(name, arguments)
    assert (made.method, made.path) == ("POST", "/api/requests")
    return json.loads(made.body)


def refusal(name: str, arguments: dict[str, Any]) -> str:
    with pytest.raises(Refused) as told:
        app_call(name, arguments)
    return told.value.detail


def test_the_ten_are_served_with_their_kinds() -> None:
    assert set(JOB_TOOLS) <= served_tools()
    assert {name for name in JOB_TOOLS if KINDS[name] == PERSON} == set(CONFIRMED)
    assert {KINDS[name] for name in set(JOB_TOOLS) - set(CONFIRMED)} == {DIRECT}


def test_each_call_is_one_request_with_one_step() -> None:
    assert body("reindex_source", {"source": ID}) == {
        "source": ID,
        "expected_digest": None,
        "steps": [{"action": "reindex"}],
    }
    for name in NO_ARGUMENTS:
        assert body(name, {}) == {
            "source": None,
            "expected_digest": None,
            "steps": [{"action": name}],
        }
    assert body("rebuild_index", {})["steps"] == [{"action": "rebuild_index"}]
    assert body("repair_content_store", REPAIR)["steps"] == [
        {"action": "repair_content_store", **REPAIR}
    ]
    for name, given in (("count_revisions", COUNT), ("remove_revisions", REMOVE)):
        assert body(name, given)["steps"] == [{"action": name, **given}]


@pytest.mark.parametrize("name", JOB_TOOLS)
def test_an_argument_that_the_tool_does_not_have(name: str) -> None:
    given: dict[str, Any] = {"reindex_source": {"source": ID}, "repair_content_store": REPAIR}
    given |= {"count_revisions": COUNT, "remove_revisions": REMOVE}
    extra = "sample" if name == "remove_revisions" else "expected_digest"  # it has the latter
    arguments = {**given.get(name, {}), extra: "0" * 64}
    assert refusal(name, arguments) == "invalid"


def test_what_is_missing_and_what_is_no_flag() -> None:
    assert refusal("reindex_source", {}) == "invalid source"
    assert refusal("reindex_source", {"source": "wiki"}) == "invalid source"
    for flag in REPAIR:
        without = {key: value for key, value in REPAIR.items() if key != flag}
        assert refusal("repair_content_store", without) == f"invalid {flag}"
        for wrong in (None, 0, 1, "true"):
            assert refusal("repair_content_store", {**REPAIR, flag: wrong}) == f"invalid {flag}"


def test_an_option_of_the_repair_has_no_default() -> None:
    schema = mcp_texts.SCHEMAS["repair_content_store"]
    assert sorted(schema["required"]) == ["allow_missing", "allow_unknown"]
    assert not any("default" in each for each in schema["properties"].values())


@pytest.mark.parametrize(
    ("field", "least", "most", "or_null"),
    [("lock_wait_seconds", 1, 86_400, False), ("grace_seconds", 0, 3_600, True)],
)
def test_the_bounds_of_the_times_of_a_rebuild(
    field: str, least: int, most: int, or_null: bool
) -> None:
    for value in (least, most, *([None] if or_null else [])):
        assert body("rebuild_index", {field: value})["steps"] == [
            {"action": "rebuild_index", field: value}
        ]
    for wrong in (least - 1, most + 1, 1.0, "1", True, *([] if or_null else [None])):
        assert refusal("rebuild_index", {field: wrong}) == f"invalid {field}"


def test_what_the_texts_say() -> None:
    tools = {tool.name: tool for tool in mcp_texts.TOOLS}
    for name in JOB_TOOLS:
        text = tools[name].description or ""
        hints = tools[name].annotations
        assert hints is not None
        assert hints.destructive_hint is (name in CONFIRMED)
        assert hints.open_world_hint is False
        assert "The answer is a request with a `number`" in text
        assert "At most 10 calls a minute that write" in text
        assert "`expired` after 24 hours" in text
        assert ("No tool here can confirm." in text) is (name in CONFIRMED)
    reindex = tools["reindex_source"].description or ""
    assert "`done` when the job is queued" in reindex
    assert "`busy` while an earlier reindex of the source has not ended" in reindex
    assert "asking again does not make that one faster" in reindex
    purge = tools["purge"].description or ""
    assert "a count of the last 24 hours" in purge
    assert "`count_purge` first" in purge
    assert "`count_revisions` of the last 24 hours" in (tools["remove_revisions"].description or "")
    assert "Check first with `check_content_store`" in (
        tools["repair_content_store"].description or ""
    )
