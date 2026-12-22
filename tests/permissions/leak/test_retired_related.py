"""M12-12 criterion 4: ``related`` around a retired collection. Real PostgreSQL, the retired corpus
of ``retired_corpus.py``; synthetic data only.

From a ``B`` item: the edge whose subject is an ``A`` item and the edge whose only evidence is an
``A`` item are hidden, the ``B``-to-``A`` edge reads with its object unresolved (as for a deleted
object), and the ``B``-to-``B`` edge with ``B`` evidence is unchanged. From an ``A`` item the
answer is empty.
"""

from __future__ import annotations

import dataclasses
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.relationships import traversal
from brain.relationships.related_types import EMPTY, Related, RelatedEdge
from tests.permissions.leak.retired_corpus import (
    FRESHNESS,
    RETIRED,
    SUBJECTS,
    AConn,
    Corpus,
    fresh_corpus,
    leaked,
    url,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
async def retired() -> AsyncIterator[Corpus]:
    async with fresh_corpus() as made:
        yield made


async def related(conn: AConn, corpus: Corpus, name: str, root: UUID) -> Related:
    subject = corpus.subject(name)
    return await traversal.related(
        conn,
        subject,
        corpus.scope(subject),
        root,
        predicates=None,
        depth=traversal.MAX_DEPTH,
        limit=100,
        freshness=FRESHNESS,
    )


def view(value: Any) -> str:
    """Every field of a ``related`` value as JSON (``fresh_until`` included)."""
    return json.dumps(dataclasses.asdict(value), default=str, sort_keys=True)


def edges(result: Related) -> dict[str, RelatedEdge]:
    return {edge.object_key: edge for edge in result.edges}


async def related_outputs(conn: AConn, corpus: Corpus) -> dict[str, str]:
    """``related`` from every item of retire-src's ``A`` and ``B``, for each subject."""
    out = {}
    for name in SUBJECTS:
        for key in ("ar", "ap", "br", "bp"):
            out[f"{name}:{key}"] = view(await related(conn, corpus, name, corpus.ids[key]))
    return out


async def _connect(corpus: Corpus) -> psycopg.AsyncConnection[Any]:
    return await psycopg.AsyncConnection.connect(corpus.url, autocommit=True)


async def test_retired_root_is_empty(retired: Corpus) -> None:
    async with await _connect(retired) as conn:
        for name in SUBJECTS:
            assert (await related(conn, retired, name, retired.ids["ar"])).edges
    await retired.retire()
    await retired.assert_retired_not_deleted()
    async with await _connect(retired) as conn:
        for name in SUBJECTS:
            random = await related(conn, retired, name, uuid.uuid4())
            assert random == EMPTY
            for item in RETIRED:
                found = await related(conn, retired, name, retired.ids[item.key])
                assert found == EMPTY
                assert view(found) == view(random)


async def test_retired_subject_and_evidence_hidden(retired: Corpus) -> None:
    async with await _connect(retired) as conn:
        for name in SUBJECTS:
            before = edges(await related(conn, retired, name, retired.ids["br"]))
            assert set(before) == {url(n) for n in ("a-to-b", "b-to-a", "b-to-b-by-a", "b-to-b")}
    await retired.retire()
    await retired.assert_retired_not_deleted()
    async with await _connect(retired) as conn:
        for name in SUBJECTS:
            for root in ("br", "bp"):
                found = await related(conn, retired, name, retired.ids[root])
                shown = edges(found)
                assert url("a-to-b") not in shown
                assert url("b-to-b-by-a") not in shown
                hidden = {retired.ids[item.key] for item in RETIRED}
                assert not {node.id for node in found.nodes} & hidden
                text = view(found) + repr(found)
                assert not leaked(text)
                for value in hidden:
                    assert str(value) not in text


async def test_retired_object_is_unresolved(retired: Corpus) -> None:
    key = url("b-to-a")
    async with await _connect(retired) as conn:
        before = edges(await related(conn, retired, "alice", retired.ids["br"]))[key]
    assert before.object_asset_id == retired.ids["ar"]
    await retired.retire()
    await retired.assert_retired_not_deleted()
    async with await _connect(retired) as conn:
        while_retired = {
            name: edges(await related(conn, retired, name, retired.ids["br"]))[key]
            for name in SUBJECTS
        }
    assert await retired.reinstate() is True
    # The same object deleted at the source instead: the answer must be the same.
    retired.rig.backend.delete(next(i.ext for i in RETIRED if i.key == "ar"))
    await retired.rig.sync()
    assert await retired.deleted_at("ar") is not None
    async with await _connect(retired) as conn:
        for name in SUBJECTS:
            deleted = edges(await related(conn, retired, name, retired.ids["br"]))[key]
            assert while_retired[name].object_asset_id is None
            assert view(while_retired[name]) == view(deleted)
            assert view(while_retired[name]) == view(
                dataclasses.replace(before, object_asset_id=None)
            )


async def test_live_edges_unchanged(retired: Corpus) -> None:
    key = url("b-to-b")
    async with await _connect(retired) as conn:
        before = {
            name: view(edges(await related(conn, retired, name, retired.ids["br"]))[key])
            for name in SUBJECTS
        }
    await retired.retire()
    await retired.assert_retired_not_deleted()
    async with await _connect(retired) as conn:
        for name in SUBJECTS:
            after = edges(await related(conn, retired, name, retired.ids["br"]))[key]
            assert view(after) == before[name]
