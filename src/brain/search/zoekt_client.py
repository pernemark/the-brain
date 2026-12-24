"""The calls to Zoekt, over ``httpx`` (``docs/work/M08-5.md`` decision 8).

Zoekt has no authentication and answers with every file it holds, so nothing it says may leave
this package before ``verify_hits``. No redirect is followed, no proxy of the environment is used,
and an answer is read with a bound in time and size. Errors have fixed text and hold nothing of a
request or answer. Without ``zoekt_url`` there is no client and no request.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

import httpx

from brain.config import Settings
from brain.search import zoekt_answer_calc as answers
from brain.search import zoekt_query_policy as query
from brain.search.code_results import CodeLines
from brain.search.search_errors import CodeIndexRejected, CodeIndexUnavailable, SearchError

CANDIDATE_BUDGET: Final = 500
QUERY_TIMEOUT: Final = 10.0
# Zoekt ends a search at QUERY_TIMEOUT; the whole exchange may take this much longer.
_TRANSFER_TIMEOUT: Final = 5.0
# No search reaches this, so it never depends on what was found: ``CANDIDATE_BUDGET`` names of at
# most ``MAX_KEY_BYTES`` escaped are under 5 MB, one file of at most ``MAX_INDEXED_FILE_BYTES`` with
# ``MATCHES_PER_FILE`` matches is under 3 MB.
MAX_RESPONSE_BYTES: Final = 16 * 1024 * 1024
# Matches of one file that Zoekt lists. Five chunks are shown.
MATCHES_PER_FILE: Final = 1000
# Above the files of any shard. Without it, Zoekt derives a limit from the size of the corpus and
# leaves files out.
_NO_MATCH_LIMIT: Final = 10_000_000
# Repositories one request names, so that none grows with their number (M08-14 decision 4).
GROUP: Final = 500
# Step 1 requests of one search that may be in flight at once (M08-20 decision 2).
GROUPS_AT_ONCE: Final = 2


@dataclass(frozen=True, slots=True, repr=False)
class Shards:
    """What Zoekt's list says of one repository: the snapshots it serves, and the files all its
    shards hold."""

    versions: frozenset[str]
    documents: int

    def __repr__(self) -> str:
        return "<Shards>"


def _groups(names: Iterable[str]) -> list[list[str]]:
    ordered = sorted(names)
    return [ordered[first : first + GROUP] for first in range(0, len(ordered), GROUP)]


def _options(files: int) -> dict[str, Any]:
    return {
        "MaxDocDisplayCount": files,
        "MaxWallTime": int(QUERY_TIMEOUT * 1_000_000_000),
        "ShardMaxMatchCount": _NO_MATCH_LIMIT,
        "TotalMaxMatchCount": _NO_MATCH_LIMIT,
    }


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

    async def _call(self, path: str, body: dict[str, Any], deadline: float | None = None) -> object:
        if self._client is None:
            raise CodeIndexUnavailable
        failure: type[SearchError] | None = None
        received = bytearray()
        try:
            async with (
                asyncio.timeout_at(self.deadline() if deadline is None else deadline),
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

    def deadline(self) -> float:
        """The time by which an exchange begun now must be over, in the event loop's clock."""
        return asyncio.get_running_loop().time() + QUERY_TIMEOUT + _TRANSFER_TIMEOUT

    async def candidates(self, text: str, asked: Mapping[str, str]) -> list[answers.FileMatch]:
        """The files that hold ``text`` in the repositories ``asked``, by name, each at its
        snapshot: for each ``GROUP`` of them, in Zoekt's order, at most ``CANDIDATE_BUDGET``, and
        the groups in their order, whichever answered first. At most ``GROUPS_AT_ONCE`` are asked
        at once. The answers hold no content.

        All requests share one deadline, and one that fails fails all: the error is that of the
        group that ended first (of several that have ended, the first in order), and the others
        are cancelled and awaited, as they are when the caller is cancelled.
        **Only for repositories the caller may read in full**: the time and any error depend on
        their content."""
        deadline = self.deadline()
        gate = asyncio.Semaphore(GROUPS_AT_ONCE)

        async def one(group: list[str]) -> list[answers.FileMatch]:
            async with gate:
                part = {name: asked[name] for name in group}
                body = {"Q": query.names_query(text, part), "Opts": _options(CANDIDATE_BUDGET)}
                answer = await self._call("/api/search", body, deadline)
                matches = answers.file_matches(answer, CANDIDATE_BUDGET)
                return [match for match in matches if match.repository in part]

        tasks = [asyncio.create_task(one(group)) for group in _groups(asked)]
        try:
            if tasks:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
            for task in tasks:
                if task.done():
                    task.result()  # raises a failed group's error, unchanged
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        return [match for task in tasks for match in task.result()]

    async def lines(
        self, text: str, file: answers.FileMatch, deadline: float
    ) -> tuple[CodeLines, ...] | None:
        """The lines of ``file`` that match ``text``, empty when only its path does; ``None`` when
        Zoekt no longer serves that version or has no text of it. **Only for a verified file**:
        whether and how this fails depends on the content."""
        options = {**_options(1), "ChunkMatches": True, "MaxMatchDisplayCount": MATCHES_PER_FILE}
        asked = query.lines_query(text, file.repository, file.version, file.name)
        body = {"Q": asked, "Opts": options}
        return answers.matching_lines(await self._call("/api/search", body, deadline), file)

    async def served(self, names: Iterable[str]) -> dict[str, frozenset[str]]:
        """The repositories of ``names`` that Zoekt holds, each with the snapshots it serves.
        All requests share one deadline, and one that fails fails all."""
        deadline = self.deadline()
        found: dict[str, frozenset[str]] = {}
        for group in _groups(names):
            answer = await self._call("/api/list", {"Q": query.list_query(group)}, deadline)
            held = answers.versions(answer)
            found |= {name: held[name] for name in group if name in held}
        return found

    async def shards(self, names: Iterable[str]) -> dict[str, Shards]:
        """What Zoekt holds of each repository of ``names`` that it holds at all."""
        found: dict[str, Shards] = {}
        for group in _groups(names):
            answer = await self._call("/api/list", {"Q": query.list_query(group)})
            held, counts = answers.versions(answer), answers.documents(answer)
            found |= {name: Shards(held[name], counts[name]) for name in group if name in held}
        return found

    async def documents_at(self, asked: Mapping[str, str]) -> dict[str, int]:
        """The files that the shards of each repository ``asked`` hold at its own snapshot."""
        found: dict[str, int] = {}
        for group in _groups(asked):
            body = {"Q": query.snapshot_list_query({name: asked[name] for name in group})}
            counts = answers.documents(await self._call("/api/list", body))
            found |= {name: counts[name] for name in group if name in counts}
        return found

    async def unknown(self, source_id: UUID, known: Collection[str]) -> set[str]:
        """The repositories Zoekt holds for a source beside those named ``known``, by mirror key.
        The one request that names them all."""
        body = {"Q": query.unknown_query(str(source_id), known)}
        found: set[str] = set()
        for name in answers.versions(await self._call("/api/list", body)):
            parsed = query.parse_name(name)
            if parsed is not None and parsed[0] == source_id and name not in known:
                found.add(parsed[1])
        return found
