"""``python -m brain.operations.retire`` (M12-5 criteria 1 to 6 and 8). Real PostgreSQL;
synthetic data only: the retired corpus of ``tests/permissions/leak/retired_corpus.py`` (made-up
sources, collections and canaries), built through the fake connector and the real sync.
"""

from __future__ import annotations

import logging
import unicodedata
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any

import psycopg
import pytest

from brain.core import coverage
from brain.core.catalog import sources
from brain.permissions import evaluator, hit_verification, views
from brain.permissions.decision_cache import DecisionCache
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.operations.retire_support import run
from tests.permissions.leak.retired_corpus import (
    FRESHNESS,
    SUBJECTS,
    Corpus,
    fresh_corpus,
    leaked,
    serialise,
)

pytestmark = pytest.mark.anyio

LOGGER = "brain.operations.retire"
A_ITEMS = ("ar", "ap")
B_ITEMS = ("br", "bp")


@pytest.fixture
async def corpus() -> AsyncIterator[Corpus]:
    async with fresh_corpus() as made:
        yield made


@pytest.fixture
def url() -> Iterator[str]:
    with temporary_database(services.database_url()) as made:
        yield made


async def _query(url: str, query: str, *params: Any) -> list[tuple[Any, ...]]:
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        cursor = await conn.execute(query.encode(), params)
        return [] if cursor.description is None else await cursor.fetchall()


async def _source(url: str, name: str, *collections: tuple[str, str]) -> None:
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        made = await sources.upsert(conn, name=name, connector_type="fake")
        for external_id, shown in collections:
            await sources.upsert_collection(conn, made.id, external_id, shown)


async def _rows(url: str) -> list[tuple[Any, ...]]:
    return await _query(url, "SELECT * FROM collections ORDER BY id")


async def _answers(corpus: Corpus, cache: DecisionCache) -> list[Any]:
    """What every subject is answered, on a connection opened now."""
    found: list[Any] = []
    async with await psycopg.AsyncConnection.connect(corpus.url, autocommit=True) as conn:
        for name in SUBJECTS:
            subject = corpus.subject(name)
            scope = corpus.scope(subject)
            shown = await evaluator.visible(
                conn,
                subject,
                scope,
                [corpus.ids[k] for k in (*A_ITEMS, *B_ITEMS)],
                freshness=FRESHNESS,
            )
            counts = await views.visible_counts(
                conn, subject, scope, corpus.rig.source_id, freshness=FRESHNESS
            )
            verified = await hit_verification.verify_hits(
                conn, subject, scope, corpus.hits(), freshness=FRESHNESS
            )
            warm = await evaluator.decide(
                conn, subject, scope, corpus.ids["ar"], freshness=FRESHNESS, cache=cache
            )
            found.append((shown, counts, serialise(verified.hits), warm.visible))
    return found


async def test_retire_hides_at_once_and_reinstate_restores(
    corpus: Corpus, capsys: pytest.CaptureFixture[str]
) -> None:
    cache = DecisionCache(3600)
    a = {corpus.ids[k] for k in A_ITEMS}
    b = {corpus.ids[k] for k in B_ITEMS}
    before = await _answers(corpus, cache)
    for shown, counts, hits, visible in before:
        assert shown == a | b
        assert visible
        assert {row.collection_id for row in counts} >= {corpus.collections[n] for n in "AB"}
        assert len(leaked(hits)) == len(A_ITEMS)

    code, out, _ = await run(capsys, corpus.url, "retire", "retire-src", "A")
    assert code == 0, out
    assert "changed: true" in out.splitlines()

    after = await _answers(corpus, cache)
    for (shown, counts, hits, visible), old in zip(after, before, strict=True):
        assert shown == b
        assert not visible  # the cache was warm with "visible"
        assert counts == [r for r in old[1] if r.collection_id != corpus.collections["A"]]
        assert leaked(hits) == []
        assert "LIVE-CANARY-003" in hits
    await corpus.assert_retired_not_deleted()

    code, out, _ = await run(capsys, corpus.url, "reinstate", "retire-src", "A")
    assert code == 0
    assert await _answers(corpus, cache) == before


async def test_coverage_is_kept(corpus: Corpus, capsys: pytest.CaptureFixture[str]) -> None:
    tables = ("assets", "asset_revisions", "coverage_items", "content_objects")

    async def taken() -> list[Any]:
        found: list[Any] = [
            await _query(corpus.url, f"SELECT count(*) FROM {table}") for table in tables
        ]
        found.append(
            await _query(
                corpus.url,
                "SELECT * FROM coverage_counts WHERE collection_id = %s",
                corpus.collections["A"],
            )
        )
        return found

    async def retired_flag() -> bool:
        async with await psycopg.AsyncConnection.connect(corpus.url, autocommit=True) as conn:
            rows = await coverage.counts(conn, corpus.rig.source_id)
        return next(r.retired for r in rows if r.collection_id == corpus.collections["A"])

    before = await taken()
    assert before[-1], "A has a counts row"
    assert (await run(capsys, corpus.url, "retire", "retire-src", "A"))[0] == 0
    assert await taken() == before
    assert await retired_flag()
    assert (await run(capsys, corpus.url, "reinstate", "retire-src", "A"))[0] == 0
    assert await taken() == before
    assert not await retired_flag()


def _since(out: str) -> str:
    return next(x for x in out.splitlines() if x.startswith("retired_since: "))


async def test_idempotence_and_refusals(url: str, capsys: pytest.CaptureFixture[str]) -> None:
    await _source(url, "one", ("c1", "First"))
    await _source(url, "two", ("c1", "Other"))
    code, first, _ = await run(capsys, url, "retire", "one", "c1")
    assert code == 0
    assert "changed: true" in first
    code, second, _ = await run(capsys, url, "retire", "one", "c1")
    assert code == 0
    assert "changed: false" in second
    assert _since(second) == _since(first)
    assert _since(first).endswith("+00:00")

    code, shown, _ = await run(capsys, url, "show", "two", "c1")
    assert code == 0
    assert shown.splitlines()[-2:] == ["state: live", "retired_since: -"]
    code, out, _ = await run(capsys, url, "reinstate", "two", "c1")
    assert code == 0
    assert "changed: false" in out

    before = await _rows(url)
    for command in ("show", "retire", "reinstate"):
        code, out, _ = await run(capsys, url, command, "nope", "c1")
        assert (code, out) == (3, "refused: unknown source\n")
        code, out, _ = await run(capsys, url, command, "one", "c2")
        assert (code, out) == (3, "refused: unknown collection\n")
    assert (await run(capsys, url, "list", "nope"))[:2] == (3, "refused: unknown source\n")
    code, out, _ = await run(capsys, url, "retire", "nope", "c1", "--json")
    assert (code, out) == (3, '{"refused": "unknown source"}\n')
    for command in ("list", "show", "retire", "reinstate"):
        assert (await run(capsys, url, command))[0] == 2
    assert (await run(capsys, url, "retire", "one"))[0] == 2
    assert await _rows(url) == before

    await _source(url, "empty")  # known, with no collection
    assert (await run(capsys, url, "list", "empty"))[:2] == (0, "")
    code, out, _ = await run(capsys, url, "retire", "empty", "c1")
    assert (code, out) == (3, "refused: unknown collection\n")


async def test_names_are_exact(url: str, capsys: pytest.CaptureFixture[str]) -> None:
    name = unicodedata.normalize("NFC", "K\u00e9-Src")
    ext = unicodedata.normalize("NFC", "K\u00e9-1")
    await _source(url, name, (ext, "Exact"))
    before = await _rows(url)
    for source, collection in (
        (name.upper(), ext),
        (name.lower(), ext),
        (f"{name} ", ext),
        (unicodedata.normalize("NFD", name), ext),
        (name, ext.upper()),
        (name, ext.lower()),
        (name, f"{ext} "),
        (name, unicodedata.normalize("NFD", ext)),
    ):
        code, out, _ = await run(capsys, url, "retire", source, collection)
        assert code == 3, (source, collection, out)
    assert await _rows(url) == before
    assert (await run(capsys, url, "retire", name, ext))[0] == 0


async def test_list_pages(url: str, capsys: pytest.CaptureFixture[str]) -> None:
    ids = [f"{prefix}{n:03d}" for prefix in ("a", "B", "\u00e9") for n in range(68)] + ["z"]
    await _source(url, "many", *((external_id, f"n-{external_id}") for external_id in ids))
    assert len(ids) == 205
    for external_id in ("B000", "z"):
        assert (await run(capsys, url, "retire", "many", external_id))[0] == 0
    seen: list[str] = []
    states: dict[str, str] = {}
    after: tuple[str, ...] = ()
    pages = 0
    while True:
        code, out, _ = await run(capsys, url, "list", "many", "--limit", "100", *after)
        assert code == 0
        pages += 1
        rows = out.splitlines()
        following = rows.pop()[len("next: ") :] if rows[-1].startswith("next: ") else None
        for row in rows:
            fields = dict(part.split(": ", 1) for part in row.split("\t"))
            assert list(fields) == ["external_id", "name", "state", "retired_since"]
            seen.append(fields["external_id"])
            states[fields["external_id"]] = fields["state"]
        if following is None:
            break
        after = ("--after", following)
    assert pages == 3
    assert seen == sorted(ids)  # code-point order, which is COLLATE "C" in UTF-8
    assert {k for k, v in states.items() if v == "retired"} == {"B000", "z"}
    code, out, _ = await run(capsys, url, "list", "many")
    assert len(out.splitlines()) == 101  # the default limit, and next:
    for bad in ("0", "1001", "x"):
        assert (await run(capsys, url, "list", "many", "--limit", bad))[0] == 2


@pytest.mark.parametrize(("count", "more"), [(1000, False), (1001, True)])
async def test_list_at_the_largest_limit(
    url: str, capsys: pytest.CaptureFixture[str], count: int, more: bool
) -> None:
    await _source(url, "big")
    await _query(
        url,
        "INSERT INTO collections (source_id, external_id, name) "
        "SELECT id, 'c' || lpad(n::text, 5, '0'), 'n' FROM sources, generate_series(1, %s) n",
        count,
    )
    code, out, _ = await run(capsys, url, "list", "big", "--limit", "1000")
    assert code == 0
    rows = out.splitlines()
    assert len(rows) == 1000 + more
    assert rows[-1].startswith("next: c01000") is more


class _CommitFails:
    """The connection, but the command's own transaction fails where it would commit."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.depth = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    async def __aenter__(self) -> _CommitFails:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.inner.close()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        async with self.inner.transaction():
            self.depth += 1
            try:
                yield
            finally:
                self.depth -= 1
            if self.depth == 0:
                raise psycopg.OperationalError("LEAK-CANARY-commit")


async def test_no_success_without_a_commit(
    url: str, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    await _source(url, "one", ("c1", "First"))
    before = await _rows(url)
    code, out, err = await run(capsys, url, "retire", "one", "c1", wrap=_CommitFails)
    assert (code, out) == (1, "")
    assert "retire: the command failed" in err
    assert "LEAK-CANARY" not in err
    assert "Traceback" not in err
    records = [r for r in caplog.records if r.name == LOGGER]
    assert [(r.getMessage(), getattr(r, "fields", None)) for r in records] == [
        ("command failed", {"exc_type": "OperationalError"})
    ]
    assert records[0].exc_info is None
    assert await _rows(url) == before


async def test_a_commit_the_database_refuses(url: str, capsys: pytest.CaptureFixture[str]) -> None:
    await _source(url, "one", ("c1", "First"))
    await _query(
        url,
        "CREATE FUNCTION refuse() RETURNS trigger LANGUAGE plpgsql AS "
        "$$BEGIN RAISE EXCEPTION 'refused at commit'; END$$",
    )
    await _query(
        url,
        "CREATE CONSTRAINT TRIGGER refuse AFTER UPDATE ON collections DEFERRABLE INITIALLY "
        "DEFERRED FOR EACH ROW EXECUTE FUNCTION refuse()",
    )
    before = await _rows(url)
    code, out, _ = await run(capsys, url, "retire", "one", "c1")
    assert (code, out) == (1, "")
    assert await _rows(url) == before


async def test_audit_records(
    url: str, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    canary = "LEAK-CANARY-7f3a"
    source, external_id = f"{canary}-source", f"{canary}-ext"
    await _source(url, source, (external_id, f"{canary}-name"))
    ((collection_id, source_id),) = await _query(url, "SELECT id, source_id FROM collections")
    ids = {"source_id": str(source_id), "collection_id": str(collection_id)}

    async def records(*argv: str, wrap: Any = None) -> list[tuple[str, Any]]:
        caplog.clear()
        await run(capsys, url, *argv, wrap=wrap)
        for record in caplog.records:
            assert canary not in f"{record.getMessage()}{record.__dict__}"
            assert record.exc_info is None
        return [
            (r.getMessage(), getattr(r, "fields", None)) for r in caplog.records if r.name == LOGGER
        ]

    caplog.set_level(logging.DEBUG)
    assert await records("retire", source, external_id) == [("collection retired", ids)]
    assert await records("retire", source, external_id) == []
    assert await records("reinstate", source, external_id) == [("collection reinstated", ids)]
    assert await records("reinstate", source, external_id) == []
    assert await records("list", source) == []
    assert await records("show", source, external_id) == []
    assert await records("retire", f"{canary}-no", external_id) == [
        ("refused", {"code": "unknown_source"})
    ]
    assert await records("retire", source, f"{canary}-no") == [
        ("refused", {"code": "unknown_collection"})
    ]
    assert await records("retire", source, external_id, wrap=_CommitFails) == [
        ("command failed", {"exc_type": "OperationalError"})
    ]
