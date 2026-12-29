"""The checker of a plan (``docs/work/M10-9.md`` decision 2). It trusts nothing in the plan: for
each citation it calls ``read`` as the caller of ``call``, with the revision and the anchor, and
compares what comes back. It shares no code with the planner."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import urlsplit

from tests.mcp.planning.plan import Citation, InvalidPlan, parse

Call = Callable[[str, dict[str, Any]], Awaitable[tuple[bool, str]]]
"""A tool call: its name and arguments give whether it is an error, and the answer's text."""

HTML_HOSTS: Final = frozenset({"docs.example.test", "wiki.example.test"})
"""The two sources of the corpus whose items are pages of HTML: the web articles and the wiki.
``lines=`` of such a page gives its markup, so a quote may be in the whole text instead."""
_PIECES: Final = 100


def fold(text: str) -> str:
    """White space folded; nothing else is changed."""
    return " ".join(text.split())


@dataclass(frozen=True)
class Refusal:
    """``step`` and ``citation`` count from 0; -1 where the whole plan is refused."""

    step: int
    citation: int
    reason: str
    answer: str = ""


class _Refused(Exception):
    def __init__(self, reason: str, answer: str = "") -> None:
        super().__init__(reason)
        self.reason, self.answer = reason, answer


async def _text_of(call: Call, asset: str, revision: str, anchor: str | None) -> tuple[str, Any]:
    """The text of the revision at ``anchor``, in all its pieces, and the answer's citation."""
    arguments: dict[str, Any] = {"asset": asset, "revision": revision}
    if anchor is not None:
        arguments["range"] = anchor
    pieces: list[str] = []
    start = 0
    for _ in range(_PIECES):
        error, text = await call("read", arguments | ({"start": start} if start else {}))
        if error:
            raise _Refused(text, text)
        answer = json.loads(text)
        if answer["status"] != "ok":
            raise _Refused(answer["status"], text)
        (result,) = answer["results"]
        if answer["warnings"] or result["warnings"]:
            raise _Refused("warning", text)
        pieces.append(result["content"])
        start = answer["next"]
        if start is None:
            return "".join(pieces), result["citation"]
    raise _Refused("too_many_pieces")


async def _check(call: Call, cited: Citation, links: frozenset[str], seen: list[str]) -> None:
    if cited.link not in links:
        raise _Refused("link_not_in_manifest")
    text, citation = await _text_of(call, cited.asset, cited.revision, cited.anchor)
    if citation["revision"] != cited.revision:
        raise _Refused("another_revision")
    if citation["link"] != cited.link:
        raise _Refused("link_not_the_items")
    text, quote = fold(text), fold(cited.quote)
    if quote not in text and cited.anchor is not None:
        whole = fold((await _text_of(call, cited.asset, cited.revision, None))[0])
        if quote in whole:
            if urlsplit(cited.link).hostname not in HTML_HOSTS:
                raise _Refused("quote_outside_the_anchor")
            text = whole
    if quote not in text:
        elsewhere = any(quote in other for other in seen)
        raise _Refused("quote_of_another_citation" if elsewhere else "quote_not_there")
    seen.append(text)


async def check(data: object, call: Call, links: frozenset[str]) -> list[Refusal]:
    """Every citation of the plan ``data`` that does not hold, and why; empty when all do."""
    try:
        plan = parse(data)
    except InvalidPlan as invalid:
        return [Refusal(-1, -1, invalid.reason)]
    refused: list[Refusal] = []
    seen: list[str] = []  # the texts of the citations that held
    for at, step in enumerate(plan.steps):
        for number, cited in enumerate(step.citations):
            try:
                await _check(call, cited, links, seen)
            except _Refused as why:
                refused.append(Refusal(at, number, why.reason, why.answer))
    return refused
