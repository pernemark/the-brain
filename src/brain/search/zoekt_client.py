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

import brain.core.h11_patterns  # noqa: F401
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
# The same for a request of step 1. Each shard Zoekt reads walks the ``branch:`` atoms of its whole
# group, so a smaller group costs less CPU (M08-22 decision 2).
NAMES_GROUP: Final = 50
# A request of step 1 first asks for this many times its group's even share of the candidates, and
# once more only where that could change what is taken (M08-29 decisions 1 and 3).
NAMES_MARGIN: Final = 3


@dataclass(frozen=True, slots=True, repr=False)
class Shards:
    """What Zoekt's list says of one repository: the snapshots it serves, and the files all its
    shards hold."""

    versions: frozenset[str]
    documents: int

    def __repr__(self) -> str:
        return "<Shards>"


def _groups(names: Iterable[str], size: int) -> list[list[str]]:
    ordered = sorted(names)
    return [ordered[first : first + size] for first in range(0, len(ordered), size)]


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
        if deadline is not None and asyncio.get_running_loop().time() >= deadline:
            raise CodeIndexUnavailable  # nothing is sent once the time is over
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

    def deadline(self, until: float | None = None) -> float:
        """The time by which an exchange begun now must be over, in the event loop's clock: never
        later than ``until``, when the caller has less time."""
        own = asyncio.get_running_loop().time() + QUERY_TIMEOUT + _TRANSFER_TIMEOUT
        return own if until is None else min(own, until)

    async def candidates(
        self, text: str, asked: Mapping[str, str], until: float | None = None
    ) -> list[answers.FileMatch]:
        """The files that hold ``text`` in the repositories ``asked``, by name, each at its
        snapshot, asked for each ``NAMES_GROUP`` of them: at most ``CANDIDATE_BUDGET`` from one
        request, and in all that many for each ``GROUP`` repositories begun, taken by place
        (``answers.by_place``). A group is first asked for a share of that and once more where
        more of it can be needed (``answers.asked_again``); the second answer then takes the place
        of the first. The answers hold no content. All requests share one deadline, and one that
        fails fails all. **Only for repositories the caller may read in full**: the time and any
        error depend on their content."""
        deadline = self.deadline(until)
        parts = [{name: asked[name] for name in one} for one in _groups(asked, NAMES_GROUP)]
        bound = CANDIDATE_BUDGET * len(_groups(asked, GROUP))
        share = answers.first_share(bound, len(parts), CANDIDATE_BUDGET, NAMES_MARGIN)
        sent: list[int] = []
        found: list[list[answers.FileMatch]] = []
        for part in parts:
            files, kept = await self._names(text, part, share, deadline)
            sent.append(files)
            found.append(kept)
        passed = [len(kept) for kept in found]
        again = answers.asked_again(sent, passed, share, bound, CANDIDATE_BUDGET)
        for group, files in again.items():
            _, found[group] = await self._names(text, parts[group], files, deadline)
        return answers.by_place(found, bound)

    async def _names(
        self, text: str, part: Mapping[str, str], files: int, deadline: float
    ) -> tuple[int, list[answers.FileMatch]]:
        """One request of step 1 for at most ``files`` files: how many Zoekt gave, and those of
        them that are of the snapshot asked for."""
        body = {"Q": query.names_query(text, part), "Opts": _options(files)}
        matches = answers.file_matches(await self._call("/api/search", body, deadline), files)
        return len(matches), [one for one in matches if part.get(one.repository) == one.version]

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

    async def served(
        self, names: Iterable[str], until: float | None = None
    ) -> dict[str, frozenset[str]]:
        """The repositories of ``names`` that Zoekt holds, each with the snapshots it serves.
        All requests share one deadline, and one that fails fails all."""
        deadline = self.deadline(until)
        found: dict[str, frozenset[str]] = {}
        for group in _groups(names, GROUP):
            answer = await self._call("/api/list", {"Q": query.list_query(group)}, deadline)
            held = answers.versions(answer)
            found |= {name: held[name] for name in group if name in held}
        return found

    async def shards(self, names: Iterable[str]) -> dict[str, Shards]:
        """What Zoekt holds of each repository of ``names`` that it holds at all."""
        found: dict[str, Shards] = {}
        for group in _groups(names, GROUP):
            answer = await self._call("/api/list", {"Q": query.list_query(group)})
            held, counts = answers.versions(answer), answers.documents(answer)
            found |= {name: Shards(held[name], counts[name]) for name in group if name in held}
        return found

    async def documents_at(self, asked: Mapping[str, str]) -> dict[str, int]:
        """The files that the shards of each repository ``asked`` hold at its own snapshot."""
        found: dict[str, int] = {}
        for group in _groups(asked, GROUP):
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
