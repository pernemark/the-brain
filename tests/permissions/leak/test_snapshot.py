"""One snapshot (amendment M03-4 prep 7): ``views`` reads through the connection it is given and
never commits, rolls back or ends a transaction. Real PostgreSQL; synthetic data only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from psycopg.pq import TransactionStatus

from brain.core.catalog import evidence
from brain.permissions import views
from tests.permissions.leak.corpus import FRESHNESS, Corpus
from tests.permissions.leak.harness import connect, planned

pytestmark = pytest.mark.anyio


async def writes(conn: psycopg.AsyncConnection[Any]) -> int:
    """Rows the transaction has written: its transaction id is assigned only by a write."""
    cursor = await conn.execute("SELECT pg_current_xact_id_if_assigned() IS NOT NULL")
    row = await cursor.fetchone()
    assert row is not None
    return int(bool(row[0]))


async def test_all_three_run_in_one_read_only_snapshot(leak_url: str, corpus: Corpus) -> None:
    subject, scope = corpus.subject("alice"), corpus.scope("alice")
    a1 = corpus.ids["a1"]
    async with await psycopg.AsyncConnection.connect(leak_url, autocommit=True) as conn:
        await conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        assert conn.info.transaction_status == TransactionStatus.INTRANS

        async def all_three() -> tuple[Any, Any, Any]:
            found = await views.get_asset(conn, subject, scope, a1, freshness=FRESHNESS)
            assert conn.info.transaction_status == TransactionStatus.INTRANS
            listed = await views.visible_assets(
                conn, subject, scope, corpus.source, limit=1000, freshness=FRESHNESS
            )
            assert conn.info.transaction_status == TransactionStatus.INTRANS
            counts = await views.visible_counts(
                conn, subject, scope, corpus.source, freshness=FRESHNESS
            )
            assert conn.info.transaction_status == TransactionStatus.INTRANS
            return found, listed, counts

        before = await all_three()
        assert before[0] is not None
        assert before[0].id == a1
        # A revocation committed meanwhile on another connection.
        async with connect(leak_url) as other:
            admins = [corpus.rig.principal("admins")]
            when = datetime.now(UTC) - timedelta(milliseconds=1)
            await evidence.record(other, a1, "known", admins, when)
        # Inside the snapshot the three still agree with each other and with the first read.
        assert await all_three() == before
        assert await writes(conn) == 0
        assert conn.info.transaction_status == TransactionStatus.INTRANS
        await conn.execute("COMMIT")

        # After the transaction, the next call sees the revocation.
        assert await views.get_asset(conn, subject, scope, a1, freshness=FRESHNESS) is None
        listed = await views.visible_assets(
            conn, subject, scope, corpus.source, limit=1000, freshness=FRESHNESS
        )
        assert planned("a1").canary not in repr(listed)
