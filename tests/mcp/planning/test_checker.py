"""M10-9 criterion 4: the checker on made-up answers, without a service. Synthetic data only."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from tests.mcp.planning.checker import check

pytestmark = pytest.mark.anyio

DOC = "https://docs.example.test/en/page"
CODE = "https://github.com/o/r/blob/x/file.py"
WIKI = "https://wiki.example.test/wiki/spaces/K/pages/1"
LINKS = frozenset({DOC, CODE, WIKI, "https://jira.example.test/jira/browse/K-1"})
AT = "lines=2-3"
QUOTE = "the medlar is kept in a cool place"
ELSEWHERE = "the quince is pruned late in winter"


class Made:
    """``read`` over made-up items: ``(asset, revision)`` gives a link, the whole text and the
    text at each anchor. Without a revision it gives the newest one."""

    def __init__(self) -> None:
        self.asked: list[dict[str, Any]] = []
        self.warnings: dict[str, list[str]] = {}
        self.answers_as: str | None = None
        self.items: dict[tuple[str, str], tuple[str, str, dict[str, str]]] = {
            ("code", "r1"): (CODE, f"{ELSEWHERE}\n{QUOTE}\n", {AT: f"{QUOTE}\n"}),
            ("code", "r2"): (CODE, "a later text of the same file\n", {AT: "a later text\n"}),
            ("page", "r1"): (DOC, f"A page. {QUOTE} {ELSEWHERE}", {AT: "<p>A page.</p>"}),
            ("wiki", "r1"): (WIKI, f"A note. {QUOTE}", {AT: "<p>A note.</p>"}),
        }

    async def __call__(self, name: str, arguments: dict[str, Any]) -> tuple[bool, str]:
        assert name == "read"
        self.asked.append(arguments)
        asset = arguments["asset"]
        known = sorted(revision for one, revision in self.items if one == asset)
        if not known:
            return True, "not_found"
        revision = arguments.get("revision", known[-1])
        if revision not in known:
            return False, json.dumps({"status": "revision_unavailable", "warnings": []})
        link, whole, parts = self.items[asset, revision]
        at = arguments.get("range")
        if at is not None and at not in parts:
            return False, json.dumps({"status": "no_such_range", "warnings": []})
        content = whole if at is None else parts[at]
        start = arguments.get("start", 0)
        piece, following = content[start : start + 25], start + 25
        result = {
            "content": piece,
            "citation": {"link": link, "revision": self.answers_as or revision, "anchor": at},
            "warnings": self.warnings.get(asset, []),
        }
        body = {"status": "ok", "warnings": [], "results": [result]}
        return False, json.dumps(body | {"next": following if following < len(content) else None})


def citation(**changed: Any) -> dict[str, Any]:
    made = {"asset": "code", "link": CODE, "revision": "r1", "anchor": AT, "quote": QUOTE}
    return made | changed


def plan(*citations: dict[str, Any]) -> dict[str, Any]:
    steps = [{"say": "Look.", "citations": [one]} for one in citations]
    return {"work_item": "Keep fruit.", "caller": "planner", "steps": steps}


async def reasons(data: object, read: Made | None = None) -> list[str]:
    return [one.reason for one in await check(data, read or Made(), LINKS)]


async def test_a_citation_that_holds_and_what_is_asked_for_it() -> None:
    read = Made()
    spaced = citation(quote="the medlar  is kept\nin a cool place")
    page = citation(asset="page", link=DOC)  # in the whole text only: a page of HTML
    assert await reasons(plan(spaced, page), read) == []
    assert all(one["revision"] == "r1" for one in read.asked)
    assert {"asset": "code", "revision": "r1", "range": AT} in read.asked
    assert any("start" in one for one in read.asked)  # the pieces were read to the end


@pytest.mark.parametrize(("asset", "link"), [("page", DOC), ("wiki", WIKI)])
async def test_a_page_of_html_may_be_quoted_from_the_whole_text(asset: str, link: str) -> None:
    assert await reasons(plan(citation(asset=asset, link=link))) == []


async def test_an_answer_of_another_revision_is_refused() -> None:
    read = Made()
    read.answers_as = "r2"  # without a status or a warning that says so
    assert await reasons(plan(citation()), read) == ["another_revision"]


@pytest.mark.parametrize(
    ("changed", "reason"),
    [
        ({"quote": "the medlar is kept in a warm place"}, "quote_not_there"),
        ({"revision": "r0"}, "revision_unavailable"),
        ({"anchor": "lines=9-10"}, "no_such_range"),
        ({"link": "https://docs.example.test/en/other"}, "link_not_in_manifest"),
        ({"link": DOC}, "link_not_the_items"),
        ({"asset": "no such item"}, "not_found"),
        ({"quote": ELSEWHERE}, "quote_outside_the_anchor"),
    ],
)
async def test_a_citation_that_does_not_hold(changed: dict[str, Any], reason: str) -> None:
    assert await reasons(plan(citation(**changed))) == [reason]


async def test_a_quote_of_another_item_is_named() -> None:
    other = citation(asset="page", link=DOC, anchor=None, quote="A page. the medlar is kept in")
    stolen = citation(quote="A page. the medlar is kept in")
    assert await reasons(plan(other, stolen)) == ["quote_of_another_citation"]


async def test_an_answer_with_a_warning_is_refused() -> None:
    read = Made()
    read.warnings["code"] = ["stale"]
    assert await reasons(plan(citation()), read) == ["warning"]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda p: p.update(steps=[]), "no_step"),
        (lambda p: p["steps"][0].update(citations=[]), "step_without_citation"),
        (lambda p: p.update(note="more"), "unknown_key"),
        (lambda p: p["steps"][0]["citations"][0].update(score=1), "unknown_key"),
        (lambda p: p["steps"][0]["citations"][0].pop("anchor"), "missing_key"),
        (lambda p: p["steps"][0]["citations"][0].update(quote="too short"), "quote_length"),
        (lambda p: p["steps"][0]["citations"][0].update(quote="x" * 301), "quote_length"),
        (lambda p: p["steps"][0]["citations"][0].update(revision=1), "wrong_type"),
    ],
)
async def test_a_plan_that_is_not_in_the_form(change: Any, reason: str) -> None:
    data = copy.deepcopy(plan(citation()))
    change(data)
    assert await reasons(data) == [reason]
