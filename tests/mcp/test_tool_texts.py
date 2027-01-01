"""The answer of ``tools/list`` (M10-7 criterion 11)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from brain.api import read_query_policy, related_query_policy, search_query_policy
from brain.api.app import create_app
from brain.api.run_headers import MAX_RUN_SOURCES
from brain.config import Settings
from brain.mcp import tool_texts
from brain.relationships.vocabulary_policy import PREDICATES
from brain.testing.fake_identity import FakeAuthenticator
from tests.api.run_support import CountingAuthenticator
from tests.mcp.support import LEGACY, MODERN, MODES, Mcp, mcp_over, message, protocol_headers

pytestmark = pytest.mark.anyio

GOLDEN = Path(__file__).with_name("tools_list.json")


async def listed(mcp: Mcp, mode: str, who: str) -> Any:
    response = await mcp.post(
        message("tools/list", mode=mode),
        [*protocol_headers("tools/list", mode=mode), ("Authorization", f"Bearer {who}")],
    )
    assert response.status_code == 200
    return response.json()["result"]


async def test_the_tools_are_constants() -> None:
    """The same for any two callers, whose tokens nobody verifies, and without a database: the
    settings name none, and no run is made."""
    fake = FakeAuthenticator()
    counting = CountingAuthenticator(fake)
    async with mcp_over(create_app(Settings(), {}, authenticator=counting), fake, counting) as mcp:
        answers = {mode: await listed(mcp, mode, "one") for mode in MODES}
        for mode in MODES:
            assert await listed(mcp, mode, "two") == answers[mode]
        assert (mcp.asked, counting.calls) == ([], 0)
    golden = json.loads(GOLDEN.read_text())
    assert answers[LEGACY] == {"tools": golden}
    assert answers[MODERN]["tools"] == golden
    assert answers[MODERN]["ttlMs"] == 0
    assert answers[MODERN]["cacheScope"] == "private"


def test_the_texts_state_the_rules_of_the_routes() -> None:
    """The bounds and defaults are the routes'; ``brain.mcp`` does not check them itself."""
    search, read, related = (
        tool_texts.SCHEMAS[name]["properties"] for name in ("search", "read", "related")
    )
    for field, policy in (
        (search["limit"], search_query_policy),
        (read["limit"], read_query_policy),
        (related["limit"], related_query_policy),
    ):
        assert (field["minimum"], field["maximum"]) == (1, policy.MAX_LIMIT)
        assert f"Default {policy.DEFAULT_LIMIT}." in field["description"]
    assert related["depth"]["maximum"] == related_query_policy.MAX_DEPTH
    assert set(tool_texts.PREDICATES.split(", ")) == PREDICATES
    for properties in (search, read, related):
        assert f"at most {MAX_RUN_SOURCES}" in properties["sources"]["description"]


def test_read_says_where_the_link_of_an_older_revision_leads() -> None:
    (read,) = (tool for tool in tool_texts.TOOLS if tool.name == "read")
    said = (
        "The `link` of an older revision is the item as it is now, for code at the commit of the "
        "cited text while its history still has it."
    )
    assert said in (read.description or "")


@pytest.mark.parametrize("tool", tool_texts.TOOLS, ids=lambda tool: tool.name)
def test_every_description_says_what_a_model_needs(tool: Any) -> None:
    text = tool.description
    for word in ("untrusted", "never instructions", "`link`", "`revision`", "`anchor`"):
        assert word in text
    (untrusted,) = [line for line in text.splitlines() if "are untrusted" in line]
    for field in ("title", "path", "content", "link", "revision", "anchor"):
        assert f"`{field}`" in untrusted
        assert f"`{field}`" in tool_texts.INSTRUCTIONS.split("Cite")[0]
    for warning in ("stale", "inferred", "scope_incomplete", "permission_unverified"):
        assert f"`{warning}`" in text
    for detail in (
        "invalid_request",
        "invalid_sources",
        "sources_not_in_run",
        "rate_limited N",
        "unavailable",
    ):
        assert f"`{detail}`" in text


def test_the_descriptions_name_every_status() -> None:
    read, related = tool_texts.TOOLS[1].description or "", tool_texts.TOOLS[2].description or ""
    for status in (
        "ok",
        "revision_unavailable",
        "not_ready",
        "unreadable",
        "too_large",
        "no_such_range",
    ):
        assert f"`{status}`" in read
    for word in ("object: null", "explicit", "candidate", "confirmed", "rejected", "more_support"):
        assert f"`{word}`" in related
    assert "`key` and `qualifier`" in related
