"""A retriever that asks the read API as any client does (M11-6): ``GET /search``, then
``GET /read`` at what each hit cites.

``search`` is what the harness times. What an answer lacks (an incomplete scope, a hit without a
citation) is noted, not raised, so that the links it did show are still recorded and counted;
:meth:`HttpRetriever.check_hits` opens every hit after the run and gives every failed query.

A token is only ever put in the ``Authorization`` header: it is in no ``repr``, error or output.
No redirect is followed and no proxy or netrc is taken from the environment. Every error is one of
the classes below, with no text of the answer and no chained cause.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

import httpx

from brain.core import h11_patterns as h11_patterns  # httpx brings h11 in (M12-102)
from brain.evaluation.retriever import RetrievedHit
from brain.evaluation.tasks import Query

__all__ = ["HttpRetriever", "takes_address"]

INCOMPLETE: Final = frozenset({"scope_incomplete", "partial_source"})
RATE_LIMITED_TRIES: Final = 4
MAX_WAIT_SECONDS: Final = 60
MAX_BODY_BYTES: Final = 9 * 1024 * 1024
MAX_PIECES: Final = 100
_ASSET: Final = re.compile(r"[0-9a-fA-F-]{36}")  # it goes into a path


class QueryFailed(Exception):
    """Why a query counts as failed. The class name is all that is recorded."""


class ApiRefused(QueryFailed):
    pass


class ApiUnreachable(QueryFailed):
    pass


class InvalidBody(QueryFailed):
    pass


class IncompleteAnswer(QueryFailed):
    pass


class HitWithoutCitation(QueryFailed):
    pass


class HitNotOpened(QueryFailed):
    pass


class ExcerptNotInText(QueryFailed):
    pass


class FiltersNotSupported(QueryFailed):
    pass


@dataclass(frozen=True, repr=False)
class _Hit:
    asset: str
    link: str
    revision: str
    anchor: str | None
    excerpt: str | None


@dataclass(frozen=True, repr=False)
class _Answer:
    caller: str
    hits: tuple[_Hit, ...]
    fault: str | None


def _hit(raw: object) -> _Hit | None:
    """The hit of one result, or ``None`` when it has no whole citation."""
    if not isinstance(raw, dict):
        return None
    cited, asset, content = raw.get("citation"), raw.get("asset"), raw.get("content")
    if not isinstance(cited, dict) or not isinstance(asset, str) or _ASSET.fullmatch(asset) is None:
        return None
    link, revision, anchor = cited.get("link"), cited.get("revision"), cited.get("anchor")
    if not isinstance(link, str) or not link or not isinstance(revision, str) or not revision:
        return None
    if not (anchor is None or isinstance(anchor, str)):
        return None
    if not (content is None or isinstance(content, str)):
        return None
    return _Hit(asset, link, revision, anchor, content)


def _results(body: dict[str, object]) -> tuple[list[object], bool]:
    """The results of an envelope and whether it says that it measured less than asked."""
    results, warnings = body.get("results"), body.get("warnings")
    if not isinstance(results, list) or not isinstance(warnings, list):
        raise InvalidBody
    return results, any(code in warnings for code in INCOMPLETE)


def takes_address(address: str) -> bool:
    """Whether the client takes ``address``; ``http://a:b`` and ``http://[::`` it does not."""
    try:
        url = httpx.URL(address)
        return bool(url.host) and (url.port is None or 0 < url.port <= 65535)
    except (httpx.InvalidURL, ValueError):
        return False


class HttpRetriever:
    def __init__(self, address: str, tokens: dict[str, str], *, timeout: float = 30.0) -> None:
        self._tokens = dict(tokens)
        self._client = httpx.AsyncClient(
            base_url=address, timeout=timeout, follow_redirects=False, trust_env=False
        )
        self._answers: dict[tuple[str, int], _Answer] = {}

    def __repr__(self) -> str:
        return "<HttpRetriever>"

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get(self, caller: str, path: str, params: dict[str, str]) -> dict[str, object]:
        headers = {"Authorization": f"Bearer {self._tokens[caller]}"}
        for attempt in range(1, RATE_LIMITED_TRIES + 1):
            failed = False
            try:
                response = await self._client.get(path, params=params, headers=headers)
            except httpx.HTTPError:
                failed = True
            if failed:  # outside the handler: no chained error, which would hold the request
                raise ApiUnreachable
            if response.status_code != 429 or attempt == RATE_LIMITED_TRIES:
                break
            after = response.headers.get("Retry-After", "")
            seconds = int(after) if after.isascii() and after.isdigit() else 1
            await asyncio.sleep(min(seconds, MAX_WAIT_SECONDS))
        if response.status_code != 200:
            raise ApiRefused
        body: object = None
        if len(response.content) <= MAX_BODY_BYTES:
            try:
                body = response.json()
            except (ValueError, RecursionError):
                body = None
        if not isinstance(body, dict):
            raise InvalidBody
        return body

    async def search(self, caller: str, query: Query, limit: int) -> Sequence[RetrievedHit]:
        key = (query.task, query.index)
        self._answers.pop(key, None)
        if query.filters:  # the API takes none: never believe that one was applied
            raise FiltersNotSupported
        body = await self._get(caller, "/search", {"query": query.text, "limit": str(limit)})
        results, incomplete = _results(body)
        made = [_hit(raw) for raw in results[:limit]]
        hits = tuple(hit for hit in made if hit is not None)
        fault: str | None = IncompleteAnswer.__name__ if incomplete else None
        if fault is None and len(hits) != len(made):
            fault = HitWithoutCitation.__name__
        self._answers[key] = _Answer(caller, hits, fault)
        return [RetrievedHit(hit.link) for hit in hits]

    async def _open(self, caller: str, hit: _Hit) -> None:
        """Read the hit at its revision and anchor, which has to work. The passage that search
        showed stands in that text, or else in the extracted text at the same anchor
        (``form=extracted``): a passage of a document is extracted text, and the source at the
        anchor holds its markup too. It is looked for nowhere else."""
        opened = await self._text(caller, hit, {})
        passage = None if hit.excerpt is None else hit.excerpt.strip()
        if passage is None or passage in opened:
            return
        if passage not in await self._text(caller, hit, {"form": "extracted"}):
            raise ExcerptNotInText

    async def _text(self, caller: str, hit: _Hit, more: dict[str, str]) -> str:
        """The text of the hit's revision at its anchor, asked with ``more``, in all its
        pieces."""
        asked = {"revision": hit.revision} | more
        if hit.anchor is not None:
            asked["range"] = hit.anchor
        text: list[str] = []
        start = 0
        for _ in range(MAX_PIECES):
            params = asked | ({"start": str(start)} if start else {})
            try:
                body = await self._get(caller, f"/read/{hit.asset}", params)
            except ApiRefused:
                raise HitNotOpened from None
            results, incomplete = _results(body)
            if incomplete:
                raise IncompleteAnswer
            if body.get("status") != "ok" or len(results) != 1 or not isinstance(results[0], dict):
                raise HitNotOpened
            content, onward = results[0].get("content"), body.get("next")
            if not isinstance(content, str):
                raise HitNotOpened
            text.append(content)
            if onward is None:
                return "".join(text)
            if not isinstance(onward, int) or onward <= start:
                raise InvalidBody
            start = onward
        raise HitNotOpened

    async def check_hits(self) -> list[tuple[str, int, str]]:
        """``(task, index, error)`` of every answer that lacks something or holds a hit that does
        not open as shown; one entry for each such query."""
        failed: list[tuple[str, int, str]] = []
        for (task, index), answer in sorted(self._answers.items()):
            fault = answer.fault
            for hit in answer.hits:
                if fault is not None:
                    break
                try:
                    await self._open(answer.caller, hit)
                except QueryFailed as exc:
                    fault = type(exc).__name__
            if fault is not None:
                failed.append((task, index, fault))
        return failed
