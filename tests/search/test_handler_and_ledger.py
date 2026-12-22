"""Handler rules, registration, the ledger's constraints and boundaries (M08-3 criteria 14-17)."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core import engine, job_registry, jobs
from brain.core.engine_env import Env
from brain.core.http_embedder import HttpEmbedder
from brain.search import index_job
from brain.search.opensearch_client import OpenSearchClient
from brain.testing.fake_embedder import FakeEmbedder
from brain.worker import registry
from tests.search.support import Recording, World, job

SEARCH = Path(__file__).resolve().parents[2] / "src" / "brain" / "search"


@pytest.mark.anyio
async def test_two_connections_and_no_job_row_touched(world: World) -> None:
    source = await world.source()
    await world.add(source, "a")
    async with world.connect() as conn:
        await jobs.enqueue(conn, "index", job(source).payload, "sentinel")
    before = await world.rows("SELECT row_to_json(j)::text FROM jobs j")
    world.connect.peak = 0
    await world.run(source, FakeEmbedder())
    assert world.connect.peak <= 2
    assert world.connect.open == 0
    assert await world.rows("SELECT row_to_json(j)::text FROM jobs j") == before


def test_the_job_follows_extraction() -> None:
    assert (index_job.JOB_KIND, index_job.JOB_AFTER) == ("index", "extract")


@pytest.mark.anyio
@pytest.mark.parametrize("configured", [True, False])
async def test_the_registration(
    world: World, monkeypatch: pytest.MonkeyPatch, configured: bool
) -> None:
    built: list[str] = []
    closed: list[str] = []
    values: dict[str, Any] = {}
    if configured:
        values = {
            "embeddings_endpoint": "http://127.0.0.1:1",
            "embeddings_model": "m",
            "embeddings_model_version": "1",
            "embeddings_dimension": 8,
        }
    world.settings = world.make_settings(**values)

    class Embeds(HttpEmbedder):
        def __init__(self, settings: Any) -> None:
            built.append("embedder")
            super().__init__(settings)

        async def aclose(self) -> None:
            closed.append("embedder")
            await super().aclose()

    transport = Recording()

    class Searches(OpenSearchClient):
        def __init__(self, settings: Any) -> None:
            built.append("client")
            super().__init__(settings, transport)

        async def aclose(self) -> None:
            closed.append("client")
            await super().aclose()

    monkeypatch.setattr(registry, "HttpEmbedder", Embeds)
    monkeypatch.setattr(registry, "OpenSearchClient", Searches)
    env = Env(world.settings, world.connect, world.store, world.env.clock)
    world.connect.peak = 0
    async with contextlib.AsyncExitStack() as resources:
        made = await registry.job_handlers(env, resources)
        kinds = [entry.kind for entry in made]
        assert kinds.index("extract") < kinds.index("index")
        (entry,) = [e for e in made if e.kind == "index"]
        assert entry.after == "extract"
        job_registry.build(engine.handlers(env), made)
        assert built == (["embedder", "client"] if configured else ["client"])
        assert closed == []
    assert sorted(closed) == sorted(built)
    assert transport.requests == []
    assert world.connect.peak == 0


async def _indexed(world: World) -> tuple[UUID, UUID]:
    source = await world.source()
    asset = await world.add(source, "a")
    await world.run(source)
    return source, asset


@pytest.mark.anyio
async def test_a_purge_meets_the_ledger_first(world: World) -> None:
    source, asset = await _indexed(world)
    other = await world.source()
    with pytest.raises(psycopg.errors.ForeignKeyViolation) as caught:
        await world.execute("DELETE FROM assets WHERE id = %s", asset)
    assert caught.value.diag.constraint_name == "search_index_entries_asset_fk"
    revision = (await world.rows("SELECT current_revision_id FROM assets"))[0][0]
    await world.execute("UPDATE assets SET current_revision_id = NULL WHERE id = %s", asset)
    with pytest.raises(psycopg.errors.ForeignKeyViolation) as caught:
        await world.execute("DELETE FROM asset_revisions WHERE id = %s", revision)
    assert caught.value.diag.constraint_name == "search_index_entries_revision_fk"
    await world.execute("UPDATE search_index_entries SET source_id = %s", other)
    with pytest.raises(psycopg.errors.ForeignKeyViolation) as caught:
        await world.execute("DELETE FROM sources WHERE id = %s", other)
    assert caught.value.diag.constraint_name == "search_index_entries_source_fk"
    assert source != other


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("change", "constraint"),
    [
        ("chunks = 0", "chunks_range"),
        ("chunks = 10001", "chunks_range"),
        ("reason = 'something'", "reason_check"),
        ("link_outcome = 'pending'", "link_outcome_check"),
        ("meta_digest = '\\x00'::bytea", "meta_digest_length"),
    ],
)
async def test_each_check_refuses_a_bad_row(world: World, change: str, constraint: str) -> None:
    await _indexed(world)
    with pytest.raises(psycopg.errors.CheckViolation) as caught:
        await world.execute(f"UPDATE search_index_entries SET {change}")
    assert caught.value.diag.constraint_name == f"search_index_entries_{constraint}"


def test_the_package_boundaries() -> None:
    text = "".join(path.read_text() for path in SEARCH.glob("*.py"))
    for name in ("permission_evidence", "http_embedder", "brain.connectors", "brain.api"):
        assert name not in text
