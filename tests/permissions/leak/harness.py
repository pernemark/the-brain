"""The leak suite harness (M03-4 criterion 3, M08-2 criterion 10, M10-11 criterion 11): every
surface of ``brain.permissions.views``, ``hit_verification``, ``revision_facts`` and
``source_notes``, serialised, and the canary assertion. Synthetic data only.

``serialise`` renders a surface's output in every form a caller could get it: the JSON of its
fields (``dataclasses.asdict``, values as text) and its ``repr``. ``assert_no_canary`` checks that
no canary of an invisible asset appears anywhere in that text.
"""

from __future__ import annotations

import dataclasses
import json
import uuid
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import psycopg

from brain.core.principals import Subject
from brain.permissions import hit_verification, revision_facts, source_notes, views
from brain.permissions.decision_cache import DecisionCache
from brain.permissions.hit_verification import Hit
from brain.permissions.scope_policy import EffectiveScope
from tests.permissions.leak.corpus import (
    FRESHNESS,
    NEVER_SNIPPET_N,
    PLAN,
    Corpus,
    snippet_canary,
)

AConn = psycopg.AsyncConnection[Any]
NEVER = UUID("00000000-0000-4000-8000-00000000dead")  # an id no asset or source ever has
EMPTY_ASSET = "null|None"
EMPTY_LIST = "[]|[]"
EMPTY_FACTS = "{}|{}"
EMPTY_NOTES = '"frozenset()"|frozenset()'
EMPTY_VERIFIED = '{"fresh_until": null, "hits": []}|Verified(hits=(), fresh_until=None)'


def _plain(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if isinstance(value, list):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    return value


def serialise(value: Any) -> str:
    """Everything a caller can learn from ``value``: its fields as JSON, then its ``repr``."""
    return json.dumps(_plain(value), default=str, sort_keys=True) + "|" + repr(value)


def assert_no_canary(text: str, canaries: Iterable[str]) -> None:
    found = [mark for mark in canaries if mark in text]
    assert not found, f"invisible canaries in the output: {found}"


@asynccontextmanager
async def connect(url: str) -> AsyncIterator[AConn]:
    """An autocommit connection to a URL from the test fixtures."""
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        yield conn


class CountingConnection:
    """The given connection, counting the statements sent through it."""

    def __init__(self, inner: AConn) -> None:
        self.inner = inner
        self.statements = 0

    async def execute(self, query: Any, params: Any = None) -> Any:
        self.statements += 1
        return await self.inner.execute(query, params)


async def get(
    conn: AConn,
    subject: Subject,
    scope: EffectiveScope,
    asset_id: UUID,
    cache: DecisionCache | None = None,
) -> str:
    found = await views.get_asset(conn, subject, scope, asset_id, freshness=FRESHNESS, cache=cache)
    return serialise(found)


async def listed(
    conn: AConn,
    subject: Subject,
    scope: EffectiveScope,
    source_id: UUID,
    limit: int = views.MAX_LIMIT,
    cache: DecisionCache | None = None,
) -> str:
    found = await views.visible_assets(
        conn, subject, scope, source_id, limit=limit, freshness=FRESHNESS, cache=cache
    )
    return serialise(found)


async def counted(
    conn: AConn,
    subject: Subject,
    scope: EffectiveScope,
    source_id: UUID,
    cache: DecisionCache | None = None,
) -> str:
    found = await views.visible_counts(
        conn, subject, scope, source_id, freshness=FRESHNESS, cache=cache
    )
    return serialise(found)


def snippet(n: int) -> str:
    return f"snippet {snippet_canary(n)}"


def corpus_hits(corpus: Corpus) -> list[Hit[str]]:
    """One hit per corpus asset, the other source's asset and an id that never existed, each at
    its current revision as built (a random id where there is none), with snippet canaries."""
    numbers = {p.key: p.n for p in PLAN}
    hits = [
        Hit(asset_id, corpus.revisions.get(key) or uuid.uuid4(), snippet(numbers[key]))
        for key, asset_id in corpus.ids.items()
    ]
    assert corpus.other_asset is not None
    other_revision = corpus.revisions.get("other") or uuid.uuid4()
    hits.append(Hit(corpus.other_asset, other_revision, snippet(21)))
    hits.append(Hit(NEVER, uuid.uuid4(), snippet(NEVER_SNIPPET_N)))
    return hits


async def verified(
    conn: AConn,
    subject: Subject,
    scope: EffectiveScope,
    hits: list[Hit[str]],
    cache: DecisionCache | None = None,
) -> str:
    found = await hit_verification.verify_hits(
        conn, subject, scope, hits, freshness=FRESHNESS, cache=cache
    )
    return serialise(found)


async def current_facts(
    conn: AConn,
    subject: Subject,
    scope: EffectiveScope,
    asset_ids: list[UUID],
    cache: DecisionCache | None = None,
) -> str:
    found = await revision_facts.current(
        conn, subject, scope, asset_ids, freshness=FRESHNESS, cache=cache
    )
    return serialise(found)


async def pinned_facts(
    conn: AConn,
    subject: Subject,
    scope: EffectiveScope,
    asset_id: UUID,
    name: str,
    cache: DecisionCache | None = None,
) -> str:
    found = await revision_facts.pinned(
        conn, subject, scope, asset_id, name, freshness=FRESHNESS, cache=cache
    )
    return serialise(found)


async def noted(
    conn: AConn, subject: Subject, scope: EffectiveScope, source_ids: list[UUID]
) -> str:
    return serialise(await source_notes.partial_sources(conn, subject, scope, source_ids))


def empty_output(key: str) -> str:
    """The output of a surface that shows nothing."""
    if key.startswith(("get:", "pin:")):
        return EMPTY_ASSET
    if key.startswith("facts:"):
        return EMPTY_FACTS
    if key.startswith("notes:"):
        return EMPTY_NOTES
    return EMPTY_VERIFIED if key.startswith("verify:") else EMPTY_LIST


async def every_surface(
    conn: AConn,
    corpus: Corpus,
    subject: Subject,
    scope: EffectiveScope,
    cache: DecisionCache | None = None,
) -> dict[str, str]:
    """The serialised output of every surface for this pair: ``get_asset`` for every asset of the
    corpus, the other source's asset and an id that never existed; ``visible_assets`` and
    ``visible_counts`` for both sources and a source that never existed; ``verify_hits`` over
    :func:`corpus_hits`; ``revision_facts.current`` over every asset, ``pinned`` for each at its
    current revision as built, and ``partial_sources`` over the three sources."""
    out: dict[str, str] = {}
    targets = {**corpus.ids, "other": corpus.other_asset, "never": NEVER, "random": uuid.uuid4()}
    for key, asset_id in targets.items():
        assert asset_id is not None
        out[f"get:{key}"] = await get(conn, subject, scope, asset_id, cache)
        name = corpus.names.get(key, "no-revision")
        out[f"pin:{key}"] = await pinned_facts(conn, subject, scope, asset_id, name, cache)
    sources = {"main": corpus.source, "other": corpus.other.source_id, "never": NEVER}
    for key, source_id in sources.items():
        out[f"list:{key}"] = await listed(conn, subject, scope, source_id, cache=cache)
        out[f"counts:{key}"] = await counted(conn, subject, scope, source_id, cache)
    out["verify:all"] = await verified(conn, subject, scope, corpus_hits(corpus), cache)
    every_id = [asset_id for asset_id in targets.values() if asset_id is not None]
    out["facts:all"] = await current_facts(conn, subject, scope, every_id, cache)
    out["notes:all"] = await noted(conn, subject, scope, list(sources.values()))
    return out


def planned(key: str) -> Any:
    return next(p for p in PLAN if p.key == key)
