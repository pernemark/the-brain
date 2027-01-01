"""What ``retire reinstate`` says of search is what happens (M12-131): the items that an index job
took out meanwhile are found again only after the next sync. Synthetic data only; real PostgreSQL
and OpenSearch, the real sync, extract and index handlers."""

from __future__ import annotations

from collections.abc import Iterator

import psycopg
import pytest

from brain.permissions.permission_policy import Freshness
from brain.search import index_job
from brain.search.document_search import search_documents
from brain.search.opensearch_client import OpenSearchClient
from tests.core.engine_support import Rig, make_rig
from tests.operations.gap_support import add, extract, name_of
from tests.operations.retire_support import run
from tests.search.query_support import person, scope
from tests.search.support import World, job
from tests.worker.support import restored_logging

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def _logging() -> Iterator[None]:
    with restored_logging():
        yield


async def _indexed(rig: Rig, client: OpenSearchClient, index: World) -> None:
    """The jobs that follow a sync."""
    await extract(rig)
    await index_job.build_handler(rig.env, None, client)(job(rig.source_id))
    await index.refresh()


async def _found(rig: Rig, client: OpenSearchClient) -> int:
    subject = person(rig.principal("g"))
    async with await psycopg.AsyncConnection.connect(rig.url) as conn:
        results = await search_documents(
            conn,
            subject,
            scope(subject, rig.source_id),
            "x",
            limit=5,
            freshness=Freshness(86_400),
            client=client,
            alias=rig.settings.search_index,
            embedder=None,
            clock=rig.clock,
        )
    return len(results.hits)


async def test_a_reinstated_item_is_found_only_after_the_next_sync(
    db_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    index = World(db_url)  # for its alias, and to refresh and drop its indexes
    async with make_rig(
        db_url, search_url=index.url, search_index=index.alias, search_index_replicas=0
    ) as rig:
        client = OpenSearchClient(rig.settings)
        try:
            rig.backend.collection("A", "First")
            add(rig, "x", "A")
            await rig.sync("one")
            await _indexed(rig, client, index)
            assert await _found(rig, client) == 1
            name = await name_of(rig)

            assert (await run(capsys, db_url, "retire", name, "A"))[0] == 0
            await _indexed(rig, client, index)  # an index job while the collection is retired
            code, out, _ = await run(capsys, db_url, "reinstate", name, "A")
            assert code == 0
            assert (
                "search finds those that an index job took out meanwhile only after the next sync, "
                "reconcile or reindex of the source" in out
            )
            assert "items that the source changed meanwhile" in out
            assert await _found(rig, client) == 0

            await rig.sync("two")
            await _indexed(rig, client, index)
            assert await _found(rig, client) == 1
        finally:
            await client.aclose()
            await index.drop_indexes()
