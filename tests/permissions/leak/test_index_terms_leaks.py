"""Index filter terms over the leak corpus (M08-2 criteria 4 and 9). Real PostgreSQL; synthetic
data only.

``terms_for_assets`` is run over every asset of the corpus, and the stored fields
(``IndexTerms.fields()``) form a simulated index. ``matches`` with each subject's ``query_filter``
stands in for the index's query (M08-4 compares the real one with it)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg.pq import TransactionStatus

from brain.permissions import evaluator, index_terms
from brain.permissions.index_terms_policy import (
    IndexTerms,
    matches,
    principal_term,
    query_filter,
)
from tests.permissions.leak.corpus import FRESHNESS, SUBJECTS, Corpus
from tests.permissions.leak.harness import NEVER, AConn, CountingConnection, connect

pytestmark = pytest.mark.anyio
# Evidence that grants nobody: unknown, error, stale, none at all, and platform principals.
UNUSABLE = ("u1", "e1", "st1", "x2", "p1")


def all_ids(corpus: Corpus) -> list[UUID]:
    assert corpus.other_asset is not None
    return [*corpus.ids.values(), corpus.other_asset, NEVER, uuid.uuid4()]


async def simulated_index(conn: Any, corpus: Corpus) -> dict[UUID, dict[str, object]]:
    made = await index_terms.terms_for_assets(conn, all_ids(corpus), freshness=FRESHNESS)
    return {asset_id: terms.fields() for asset_id, terms in made.items()}


def matched(
    index: dict[UUID, dict[str, object]], corpus: Corpus, name: str, *sources: UUID
) -> set[UUID]:
    query = query_filter(corpus.subject(name), corpus.scope(name, *sources), datetime.now(UTC))
    assert query is not None
    return {asset_id for asset_id, fields in index.items() if matches(fields, query)}


@pytest.mark.parametrize("name", SUBJECTS)
async def test_every_visible_asset_matches_its_subjects_filter(
    conn: AConn, corpus: Corpus, name: str
) -> None:
    index = await simulated_index(conn, corpus)
    subject = corpus.subject(name)
    both = (corpus.source, corpus.other.source_id)
    planned = {corpus.ids[p.key] for p in corpus.visible(name)}
    for sources, expected in (((corpus.source,), planned), (both, planned | {corpus.other_asset})):
        scope = corpus.scope(name, *sources)
        shown = await evaluator.visible(conn, subject, scope, all_ids(corpus), freshness=FRESHNESS)
        assert shown == expected  # the evaluator agrees with the plan, so the check is not vacuous
        found = matched(index, corpus, name, *sources)
        assert shown <= found
        assert corpus.ids["a3"] in found  # public, through the public term


async def test_unusable_evidence_matches_no_subject(conn: AConn, corpus: Corpus) -> None:
    index = await simulated_index(conn, corpus)
    both = (corpus.source, corpus.other.source_id)
    for key in UNUSABLE:
        asset_id = corpus.ids[key]
        assert asset_id in index  # live: it has a document, which matches nothing
        for name in SUBJECTS:
            assert asset_id not in matched(index, corpus, name, *both), (key, name)
    for key in ("u1", "e1", "x2", "p1"):
        assert index[corpus.ids[key]]["perm_terms"] == []
        assert index[corpus.ids[key]]["perm_fresh_until"] == 0
    # st1 is known evidence whose window ended: terms, but a freshness end in the past.
    stale = index[corpus.ids["st1"]]
    assert stale["perm_terms"]
    fresh_until = stale["perm_fresh_until"]
    assert type(fresh_until) is int
    assert fresh_until < int(datetime.now(UTC).timestamp() * 1000)
    # p1: neither the platform principals' terms nor any other.
    platform = {principal_term("user:id/alice"), principal_term("service:name/indexer")}
    stored = {t for f in index.values() for t in cast(list[str], f["perm_terms"])}
    assert not platform & stored


async def test_deleted_tombstones_and_unknown_ids_get_no_terms(conn: AConn, corpus: Corpus) -> None:
    index = await simulated_index(conn, corpus)
    for key in ("d1", "t1"):
        assert corpus.ids[key] not in index
    assert NEVER not in index
    assert len(index) == len(corpus.ids) - 2 + 1  # every live asset of the corpus and the other


async def test_the_other_sources_public_asset_needs_its_source_in_the_filter(
    conn: AConn, corpus: Corpus
) -> None:
    index = await simulated_index(conn, corpus)
    other = corpus.other_asset
    assert other is not None
    assert index[other]["perm_terms"] == [principal_term("public")]
    for name in SUBJECTS:
        assert other not in matched(index, corpus, name)  # the main source only
        assert other in matched(index, corpus, name, corpus.source, corpus.other.source_id)


class FailingReads:
    """The given connection, except that every statement fails."""

    def __init__(self, inner: AConn) -> None:
        self.inner = inner

    async def execute(self, query: Any, params: Any = None) -> Any:
        raise psycopg.OperationalError("read failed")


async def test_a_failing_read_raises_and_gives_no_terms(conn: AConn, corpus: Corpus) -> None:
    failing: Any = FailingReads(conn)
    with pytest.raises(psycopg.OperationalError):
        await index_terms.terms_for_assets(failing, all_ids(corpus), freshness=FRESHNESS)


@pytest.mark.parametrize(
    "ids",
    [
        [uuid.uuid4() for _ in range(index_terms.MAX_ASSETS + 1)],
        ["00000000-0000-4000-8000-000000000001"],
        [uuid.uuid4(), None],
        "00000000-0000-4000-8000-000000000001",
        {uuid.uuid4(): 1},
        (value for value in [uuid.uuid4()]),
    ],
    ids=["too many", "str id", "none id", "a str", "a dict", "a generator"],
)
async def test_bad_ids_are_refused_before_any_read(conn: AConn, ids: Any) -> None:
    counting: Any = CountingConnection(conn)
    text = "asset_ids must be a list, tuple or set of at most 1000 UUIDs"
    with pytest.raises(ValueError, match=f"^{text}$"):
        await index_terms.terms_for_assets(counting, ids, freshness=FRESHNESS)
    assert counting.statements == 0


async def test_the_maximum_number_of_ids_is_accepted(conn: AConn, corpus: Corpus) -> None:
    ids = [corpus.ids["a1"], *(uuid.uuid4() for _ in range(index_terms.MAX_ASSETS - 1))]
    made = await index_terms.terms_for_assets(conn, frozenset(ids), freshness=FRESHNESS)
    assert set(made) == {corpus.ids["a1"]}
    assert type(made[corpus.ids["a1"]]) is IndexTerms


async def test_terms_are_read_inside_the_callers_snapshot(leak_url: str, corpus: Corpus) -> None:
    """Criterion 9: no commit, rollback or connection of its own."""
    a1 = corpus.ids["a1"]
    async with connect(leak_url) as conn:
        await conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        first = await index_terms.terms_for_assets(conn, [a1], freshness=FRESHNESS)
        assert conn.info.transaction_status == TransactionStatus.INTRANS
        async with connect(leak_url) as other:
            await other.execute("UPDATE assets SET deleted_at = now() WHERE id = %s", (a1,))
        again = await index_terms.terms_for_assets(conn, [a1], freshness=FRESHNESS)
        assert again == first
        assert set(first) == {a1}
        assert conn.info.transaction_status == TransactionStatus.INTRANS
        await conn.execute("COMMIT")
        assert await index_terms.terms_for_assets(conn, [a1], freshness=FRESHNESS) == {}
