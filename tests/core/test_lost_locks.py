"""What a sync still writes after the session of its checkpoint lock has ended (M12-63,
``docs/developer-commands.md``, "Locks that guard a write outside PostgreSQL"). Real PostgreSQL
and S3, synthetic content only. The mirrors are in ``tests/operations/test_lost_locks.py``.
"""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from hashlib import sha256
from typing import Any

import psycopg
import pytest

from brain.core import content_purge
from brain.core.content_store import ContentStore
from brain.core.s3_content_store import S3ContentStore
from tests.core.conftest import S3Env
from tests.core.content_store_support import ledger_rows, set_age
from tests.core.engine_support import Rig
from tests.core.lost_lock_support import CHECKPOINT_ROW, Gate, lost_lock

pytestmark = pytest.mark.anyio

OLD, NEW = b"the older text", b"the newer text"


async def purged(rig: Rig, store: ContentStore) -> int:
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        row = await (await conn.execute("SELECT now()")).fetchone()
        assert row is not None
        return await content_purge.purge_blobs(conn, store, content_purge.blob_cutoff(row[0]))


async def test_the_late_blob_of_a_batch_changes_nothing_and_goes_with_the_purge(
    rig: Rig, s3_env: S3Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first sync has read the older text and stores it when the second has committed the
    newer one. Mutation: no reference check in ``content_purge``, or its page without the blobs
    that no revision ever named."""
    store = S3ContentStore(s3_env.settings, rig.pool.connection)
    rig.env = dataclasses.replace(rig.env, store=store)
    rig.add("a", OLD)
    put = Gate()
    monkeypatch.setattr(store, "put", put.before(store.put))
    async with lost_lock(rig.url, CHECKPOINT_ROW, rig.sync(), put) as first:
        rig.backend.change("a", NEW)
        await rig.sync()
        state: tuple[Any, ...] = (await rig.asset("a"), await rig.revisions("a"))
        assert await rig.sees("a")
    assert isinstance(first.exception(), psycopg.OperationalError)
    old, new = sha256(OLD).hexdigest(), sha256(NEW).hexdigest()
    assert (await rig.asset("a"), await rig.revisions("a")) == state
    assert await rig.sees("a")
    assert [status for _, status, _ in await rig.runs()].count("succeeded") == 1
    assert await ledger_rows(rig.url, old)  # stored, and named by nothing
    assert len(s3_env.backdoor.keys(old)) == 1
    assert await purged(rig, store) == 0  # within the grace
    for content_hash in (old, new):
        await set_age(rig.url, content_hash, timedelta(days=2))
    assert await purged(rig, store) == 1
    assert (await ledger_rows(rig.url, old), s3_env.backdoor.keys(old)) == ([], [])
    assert await store.get(new) == NEW
