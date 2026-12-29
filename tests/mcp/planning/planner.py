"""The planner that is a script (``docs/work/M10-9.md`` decision 3). **It makes no judgement: it
shows that the way holds, not that a plan is any good.** For each question it searches, reads the
best hits, follows ``related`` from the best of them and reads what it found there. A quote is
always text that ``read`` gave. It runs, opens and follows nothing that a text says (D11)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from tests.mcp.planning.checker import Call, fold
from tests.mcp.planning.plan import QUOTE_LEAST

_HITS: Final = 2
_QUOTE: Final = 200
_PIECES: Final = 100


@dataclass
class Planned:
    data: dict[str, Any]
    from_related: list[str] = field(default_factory=list)  # assets that ``related`` led to


async def _answer(call: Call, name: str, arguments: dict[str, Any]) -> Any:
    error, text = await call(name, arguments)
    assert not error, (name, arguments, text)
    return json.loads(text)


async def _read(call: Call, asset: str, revision: str, anchor: str | None) -> tuple[str, Any]:
    arguments: dict[str, Any] = {"asset": asset, "revision": revision}
    if anchor is not None:
        arguments["range"] = anchor
    pieces: list[str] = []
    start = 0
    for _ in range(_PIECES):
        answer = await _answer(call, "read", arguments | ({"start": start} if start else {}))
        (result,) = answer["results"]
        pieces.append(result["content"] or "")
        start = answer["next"]
        if start is None:
            break
    return "".join(pieces), result["citation"]


def _quote(passage: str, text: str) -> str | None:
    """The first line of ``passage`` that is long enough and stands in ``text``."""
    there = fold(text)
    for line in passage.splitlines():
        quote = fold(line)[:_QUOTE].strip()
        if len(quote) >= QUOTE_LEAST and quote in there:
            return quote
    return None


async def _cite(call: Call, result: dict[str, Any], anchor: str | None) -> dict[str, Any] | None:
    """A citation of ``result``, after reading it; ``None`` when it has no quotable line."""
    asset, revision = result["asset"], result["citation"]["revision"]
    text, citation = await _read(call, asset, revision, anchor)
    quote = _quote(result["content"] or "", text)
    if quote is None and anchor is not None and text.lstrip().startswith("<"):
        # The markup of a page: its words are in the whole text of the same revision.
        whole, _ = await _read(call, asset, revision, None)
        quote = _quote(result["content"] or "", whole) or _quote(whole, whole)
    quote = quote or _quote(text, text)
    if quote is None:
        return None
    return {
        "asset": asset,
        "link": citation["link"],
        "revision": citation["revision"],
        "anchor": anchor,
        "quote": quote,
    }


async def _neighbour(call: Call, asset: str, cited: set[str]) -> tuple[dict[str, Any], str] | None:
    """The first item not yet cited that an edge joins to ``asset``, and the edge's predicate."""
    found = await _answer(call, "related", {"asset": asset})
    nodes = {node["asset"]: node for node in found["results"]}
    for edge in found["edges"]:
        other = edge["object"] if edge["subject"] == asset else edge["subject"]
        if other is not None and other != asset and other not in cited:
            return nodes[other], edge["predicate"]
    return None


async def plan(call: Call, work_item: str, questions: Sequence[str], caller: str) -> Planned:
    made = Planned({"work_item": work_item, "caller": caller, "steps": []})
    steps: list[dict[str, Any]] = made.data["steps"]
    cited: set[str] = set()
    for question in questions:
        found = await _answer(call, "search", {"query": question, "limit": 5})
        hits = [hit for hit in found["results"] if hit["asset"] not in cited][:_HITS]
        best: str | None = None
        for hit in hits:
            citation = await _cite(call, hit, hit["citation"]["anchor"])
            if citation is None:
                continue
            cited.add(hit["asset"])
            best = best or hit["asset"]
            say = f"For '{question}', start from {hit['title'] or hit['path']}."
            steps.append({"say": say, "citations": [citation]})
        if best is None or (near := await _neighbour(call, best, cited)) is None:
            continue
        node, predicate = near
        citation = await _cite(call, node, None)
        if citation is not None:
            cited.add(node["asset"])
            made.from_related.append(node["asset"])
            say = f"Then look at {node['title'] or node['path']} ({predicate})."
            steps.append({"say": say, "citations": [citation]})
    return made
