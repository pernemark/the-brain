"""The calls to Zoekt, over ``httpx`` (``docs/work/M08-5.md`` decision 8).

Zoekt has no authentication and answers with every file it holds, so nothing it says may leave
this package before ``verify_hits``. No redirect is followed, no proxy of the environment is used,
and an answer is read with a bound in time and size. Errors have fixed text and hold nothing of a
request or answer. Without ``zoekt_url`` there is no client and no request.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Final
from uuid import UUID

import httpx

from brain.config import Settings
from brain.search import zoekt_answer_calc as answers
from brain.search import zoekt_query_policy as query
from brain.search.search_errors import CodeIndexRejected, CodeIndexUnavailable, SearchError

CANDIDATE_BUDGET: Final = 500
QUERY_TIMEOUT: Final = 10.0
# Zoekt ends a search at QUERY_TIMEOUT; the whole exchange may take this much longer.
_TRANSFER_TIMEOUT: Final = 5.0
MAX_RESPONSE_BYTES: Final = 16 * 1024 * 1024


def _parse(content: bytes) -> object:
    parsed: object = None
    failed = False
    try:
        parsed = json.loads(content)
    except (ValueError, RecursionError):  # the error holds the content: dropped, never chained
        failed = True
    if failed:
        raise CodeIndexRejected
    return parsed


class ZoektClient:
    """One connection pool to the configured server. Building it makes no request."""

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self._client: httpx.AsyncClient | None = None
        if settings.zoekt_url is not None:
            self._client = httpx.AsyncClient(
                base_url=settings.zoekt_url,
                timeout=QUERY_TIMEOUT + _TRANSFER_TIMEOUT,
                follow_redirects=False,
                trust_env=False,
                headers={"Accept-Encoding": "identity"},
                transport=transport,
            )

    def __repr__(self) -> str:
        return "<ZoektClient>"

    @property
    def configured(self) -> bool:
        return self._client is not None

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    async def _call(self, path: str, body: dict[str, Any]) -> object:
        if self._client is None:
            raise CodeIndexUnavailable
        failure: type[SearchError] | None = None
        received = bytearray()
        try:
            async with (
                asyncio.timeout(QUERY_TIMEOUT + _TRANSFER_TIMEOUT),
                self._client.stream("POST", path, json=body) as response,
            ):
                if response.status_code != 200:
                    failed = response.status_code >= 500
                    failure = CodeIndexUnavailable if failed else CodeIndexRejected
                else:
                    async for piece in response.aiter_bytes():
                        received += piece
                        if len(received) > MAX_RESPONSE_BYTES:
                            failure = CodeIndexRejected
                            break
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError):
            failure = CodeIndexUnavailable
        if failure is not None:
            raise failure  # outside the handler: the cause, with its URL, is not chained
        return _parse(bytes(received))

    async def search(self, text: str) -> list[answers.FileMatch]:
        """The files that match the query ``text`` (``zoekt_query_policy.search_query``), in
        Zoekt's order, at most ``CANDIDATE_BUDGET``. They are unverified."""
        options = {
            "MaxDocDisplayCount": CANDIDATE_BUDGET,
            "ChunkMatches": True,
            "MaxWallTime": int(QUERY_TIMEOUT * 1_000_000_000),
        }
        answer = await self._call("/api/search", {"Q": text, "Opts": options})
        return answers.file_matches(answer, CANDIDATE_BUDGET)

    async def snapshots(self, source_id: UUID) -> dict[str, frozenset[str]]:
        """The repositories Zoekt holds for a source, by mirror key, each with the snapshots it
        serves."""
        answer = await self._call("/api/list", {"Q": query.restriction([str(source_id)])})
        found: dict[str, frozenset[str]] = {}
        for name, held in answers.versions(answer).items():
            parsed = query.parse_name(name)
            if parsed is not None and parsed[0] == source_id:
                found[parsed[1]] = held
        return found
