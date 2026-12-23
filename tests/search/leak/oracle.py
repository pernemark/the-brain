"""The oracle of the search leak suite (M08-7 decision 1): one way to ask each of the three
functions, with what both engines were asked and answered, and the checks on it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

import httpx

from brain.core.embeddings import Embedder
from brain.core.principals import Subject
from brain.permissions.decision_cache import DecisionCache
from brain.permissions.permission_policy import Freshness
from brain.permissions.revision_facts import RevisionFacts
from brain.permissions.scope_policy import EffectiveScope
from brain.search.code_results import CodeResults
from brain.search.code_search import search_code
from brain.search.combined_results import SearchResults
from brain.search.combined_search import search
from brain.search.document_results import DocumentResults
from brain.search.document_search import search_documents
from brain.search.opensearch_client import OpenSearchClient
from brain.search.zoekt_client import ZoektClient
from tests.search import query_support as q
from tests.search.combined_support import Both, line_requests
from tests.search.leak.canaries import WORD
from tests.search.leak.world import EMBEDDER, S

Function = Literal["search", "documents", "code"]
Results = SearchResults | DocumentResults | CodeResults
NOTHING = SearchResults((), False, False, None)


@dataclass
class Asked:
    """An answer, the exchanges that gave it, and the facts ``usable`` was shown."""

    value: Results
    opensearch: q.Tapped
    zoekt: q.Tapped
    judged: list[RevisionFacts] = field(default_factory=list)

    @property
    def ids(self) -> list[UUID]:
        if isinstance(self.value, SearchResults):
            return [hit.facts.asset.id for hit in self.value.hits]
        return [hit.asset.id for hit in self.value.hits]

    @property
    def requests(self) -> int:
        return len(self.opensearch.exchanges) + len(self.zoekt.exchanges)

    def offered(self) -> set[UUID]:
        """The assets OpenSearch's search answers name."""
        return {UUID(asset) for asset, _ in self.opensearch.candidates()}

    def fetched(self) -> set[UUID]:
        """The assets whose text OpenSearch was asked for."""
        return {
            UUID(doc["_id"].split(":")[0])
            for done in self.opensearch.of("/_mget")
            for doc in done.request["docs"]
        }

    def listed(self) -> dict[str, set[str]]:
        """The snapshots of each repository Zoekt's list names."""
        return {
            one["Repository"]["Name"]: {b["Version"] for b in one["Repository"]["Branches"]}
            for done in self.zoekt.of("/api/list")
            for one in done.answer["List"]["Repos"] or []
        }

    def code_queries(self) -> list[str]:
        return [done.request["Q"] for done in self.zoekt.of("/api/search")]

    def line_queries(self) -> list[str]:
        return line_requests(self.zoekt)

    def code_offered(self) -> set[str]:
        """The repositories of the files Zoekt's search answers hold."""
        return {
            match["Repository"]
            for done in self.zoekt.of("/api/search")
            for match in done.answer["Result"]["Files"] or []
        }

    def sent(self) -> str:
        """Everything either engine was sent."""
        done = [*self.opensearch.exchanges, *self.zoekt.exchanges]
        return "\n".join(one.path + one.sent.decode() for one in done)


async def ask(
    both: Both,
    function: Function,
    *sources: UUID,
    text: str = WORD,
    who: Subject = S,
    scope: EffectiveScope | None = None,
    limit: int = 50,
    freshness: Freshness = q.DAY,
    embedder: Embedder | None = EMBEDDER,
    cache: DecisionCache | None = None,
    usable: Callable[[RevisionFacts], bool] | None = None,
    opensearch: httpx.AsyncBaseTransport | None = None,
    zoekt: httpx.AsyncBaseTransport | None = None,
) -> Asked:
    """One call of ``function``, with a new decision cache unless one is given."""
    taps = [q.Tapped(), q.Tapped()]
    for tap, inner in zip(taps, (opensearch, zoekt), strict=True):
        if inner is not None:
            tap.inner = inner  # type: ignore[assignment]
    documents = OpenSearchClient(both.world.settings, taps[0])
    code = ZoektClient(both.code.settings(), taps[1])
    chosen = scope or q.scope(who, *sources)
    held = cache if cache is not None else DecisionCache(300)
    judged: list[RevisionFacts] = []

    def judge(facts: RevisionFacts) -> bool:
        judged.append(facts)
        return usable is None or usable(facts)

    value: Results
    try:
        async with both.world.connect() as conn:
            if function == "search":
                value = await search(
                    conn,
                    who,
                    chosen,
                    text,
                    limit=limit,
                    freshness=freshness,
                    documents=documents,
                    alias=both.world.alias,
                    embedder=embedder,
                    code=code,
                    cache=held,
                    usable=None if usable is None else judge,
                )
            elif function == "documents":
                value = await search_documents(
                    conn,
                    who,
                    chosen,
                    text,
                    limit=limit,
                    freshness=freshness,
                    client=documents,
                    alias=both.world.alias,
                    embedder=embedder,
                    cache=held,
                )
            else:
                value = await search_code(
                    conn, who, chosen, text, limit=limit, freshness=freshness, client=code
                )
    finally:
        await documents.aclose()
        await code.aclose()
    return Asked(value, taps[0], taps[1], judged)


def _not_notes(facts: RevisionFacts) -> bool:
    return not facts.asset.path.endswith("b.txt")


# Each way to ask, by name. ``usable`` is what the read API gives (M10-3): it sees only what the
# caller may see, and what it refuses is not counted.
VARIANTS: Mapping[str, tuple[Function, Mapping[str, Any]]] = {
    "search": ("search", {}),
    "search, keywords": ("search", {"embedder": None}),
    "search, all usable": ("search", {"usable": lambda _: True}),
    "search, some usable": ("search", {"usable": _not_notes}),
    "documents": ("documents", {}),
    "documents, keywords": ("documents", {"embedder": None}),
    "code": ("code", {}),
}


def variants(placement: str) -> list[str]:
    """The ways to ask that concern a placement."""
    other = {"page": "code", "code": "documents"}.get(placement)
    return [name for name, (function, _) in VARIANTS.items() if function != other]


async def by(both: Both, variant: str, *sources: UUID, **values: Any) -> Asked:
    function, given = VARIANTS[variant]
    return await ask(both, function, *sources, **{**given, **values})
