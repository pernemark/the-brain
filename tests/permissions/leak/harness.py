"""The leak suite harness (M03-4 criterion 3): every surface of ``brain.permissions.views``,
serialised, and the canary assertion. Synthetic data only.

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
from brain.permissions import views
from brain.permissions.decision_cache import DecisionCache
from brain.permissions.scope_policy import EffectiveScope
from tests.permissions.leak.corpus import FRESHNESS, PLAN, Corpus

AConn = psycopg.AsyncConnection[Any]
NEVER = UUID("00000000-0000-4000-8000-00000000dead")  # an id no asset or source ever has
EMPTY_ASSET = "null|None"
EMPTY_LIST = "[]|[]"


def _plain(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if isinstance(value, list):
        return [_plain(item) for item in value]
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


async def every_surface(
    conn: AConn,
    corpus: Corpus,
    subject: Subject,
    scope: EffectiveScope,
    cache: DecisionCache | None = None,
) -> dict[str, str]:
    """The serialised output of every surface for this pair: ``get_asset`` for every asset of the
    corpus, the other source's asset and an id that never existed; ``visible_assets`` and
    ``visible_counts`` for both sources and a source that never existed."""
    out: dict[str, str] = {}
    targets = {**corpus.ids, "other": corpus.other_asset, "never": NEVER, "random": uuid.uuid4()}
    for key, asset_id in targets.items():
        assert asset_id is not None
        out[f"get:{key}"] = await get(conn, subject, scope, asset_id, cache)
    sources = {"main": corpus.source, "other": corpus.other.source_id, "never": NEVER}
    for key, source_id in sources.items():
        out[f"list:{key}"] = await listed(conn, subject, scope, source_id, cache=cache)
        out[f"counts:{key}"] = await counted(conn, subject, scope, source_id, cache)
    return out


def planned(key: str) -> Any:
    return next(p for p in PLAN if p.key == key)
