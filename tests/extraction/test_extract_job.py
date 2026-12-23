"""The ``extract`` job (M07-2 criteria 2 to 8 and 10), on a real database with fake adapters."""

from __future__ import annotations

import asyncio
import contextlib
from types import ModuleType
from uuid import UUID, uuid4

import pytest

from brain.core import engine, job_registry
from brain.core.content_store import BlobNotFound, BlobRef, ContentStoreUnavailable
from brain.core.job_types import InvalidJob
from brain.extraction import extract_job, extractor_guard
from brain.extraction.document import Document
from brain.extraction.document_codec import decode, encode
from brain.extraction.document_policy import ADAPTER_REASONS, GUARD_REASONS
from brain.extraction.errors import DocumentTooLarge
from brain.extraction.extractor import ExtractionRequest, Extractors
from brain.extraction.records import EXTRACTION_MEDIA_TYPE, extraction_for, load_document
from brain.extraction.result import ExtractionFailure, ExtractionResult
from brain.testing.fake_content_store import FakeContentStore
from brain.worker import registry
from tests.extraction.adapter_support import Held, Turns, bound_document
from tests.extraction.job_support import (
    OTHER,
    PLAIN,
    Adapter,
    World,
    document,
    job,
    selection,
)

pytestmark = pytest.mark.anyio

SNAPSHOT = (
    "SELECT 'e', id::text, created_at::text FROM extractions UNION ALL "
    "SELECT 'l', revision_id::text, updated_at::text FROM revision_extractions ORDER BY 1, 2"
)


async def test_fetched_revisions_of_live_assets_are_extracted_and_stored(world: World) -> None:
    source = await world.source()
    added = [await world.add(source, name) for name in ("a", "b", "c")]
    adapter = Adapter()
    await world.run(source, adapter)

    assert await world.links() == {
        rev: ("extracted", None, selection("fake@1")) for _, rev in added
    }
    assert await world.rows("SELECT count(*) FROM extractions") == [(3,)]
    for name, (asset_id, revision_id) in zip(("a", "b", "c"), added, strict=True):
        expected = await Adapter().extract(ExtractionRequest(document(name), PLAIN))
        assert type(expected) is Document
        async with world.connect() as conn:
            record = await extraction_for(conn, revision_id)
        assert record is not None
        assert record.asset_id == asset_id
        loaded = await load_document(world.store, record)
        assert loaded is not None
        assert record.result_hash is not None
        stored = decode(await world.store.get(record.result_hash))
        assert encode(stored) == encode(
            ExtractionResult(stored.content_hash, PLAIN, "fake", "1", expected)
        )
        assert loaded == expected
    types = await world.rows(
        "SELECT DISTINCT o.media_type FROM content_objects o "
        "JOIN extractions e ON e.result_hash = o.content_hash"
    )
    assert types == [(EXTRACTION_MEDIA_TYPE,)]


async def test_a_second_run_writes_nothing_and_a_new_revision_is_taken_up(world: World) -> None:
    source = await world.source()
    await world.add(source, "a")
    await world.add(source, "b")
    adapter = Adapter()
    await world.run(source, adapter)
    before = await world.rows(SNAPSHOT)

    await world.run(source, adapter)
    assert await world.rows(SNAPSHOT) == before
    assert len(adapter.calls) == 2

    _, new = await world.add(source, "a", document("changed"), kind="changed")
    await world.run(source, adapter)
    assert adapter.calls[2:] == [document("changed")]
    assert (await world.links())[new] == ("extracted", None, selection("fake@1"))


async def test_one_blob_under_two_assets_and_sources_is_extracted_once(world: World) -> None:
    first, second = await world.source(), await world.source()
    _, one = await world.add(first, "a", document("same"))
    _, two = await world.add(first, "b", document("same"))
    _, three = await world.add(second, "c", document("same"))
    adapter = Adapter()
    await world.run(first, adapter)
    await world.run(second, adapter)

    assert len(adapter.calls) == 1
    ids = await world.rows("SELECT DISTINCT extraction_id FROM revision_extractions")
    assert len(ids) == 1
    assert set(await world.links()) == {one, two, three}


async def test_every_page_is_read(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(extract_job, "PAGE", 2)
    source = await world.source()
    revisions = {(await world.add(source, name))[1] for name in "abcde"}
    await world.run(source, Adapter())
    assert set(await world.links()) == revisions


async def test_only_current_fetched_revisions_of_live_assets(world: World) -> None:
    source = await world.source()
    await world.add(source, "gone")
    await world.delete(source, "gone")
    await world.delete(source, "tombstone")
    for status in ("failed", "denied", "skipped"):
        await world.add(source, status, status=status)
    _, history = await world.add(source, "h", document("old"))
    _, current = await world.add(source, "h", document("new"), kind="changed")
    adapter = Adapter()
    await world.run(source, adapter)

    assert adapter.calls == [document("new")]
    assert set(await world.links()) == {current}
    assert history not in await world.links()
    assert await world.rows("SELECT count(*) FROM extractions") == [(1,)]


async def test_a_revision_that_stops_being_current_during_extraction_is_not_linked(
    world: World,
) -> None:
    source = await world.source()
    _, old = await world.add(source, "a", document("old"))
    new: list[UUID] = []

    async def change() -> None:
        new.append((await world.add(source, "a", document("new"), kind="changed"))[1])

    adapter = Adapter()
    adapter.hook = change
    await world.run(source, adapter)
    assert old not in await world.links()

    await world.run(source, adapter)
    assert set(await world.links()) == {new[0]}
    assert adapter.calls == [document("old"), document("new")]


async def test_an_asset_deleted_during_extraction_is_not_linked(world: World) -> None:
    source = await world.source()
    await world.add(source, "a")

    async def delete() -> None:
        await world.delete(source, "a")

    adapter = Adapter()
    adapter.hook = delete
    await world.run(source, adapter)
    assert await world.links() == {}


async def test_a_revision_that_is_no_longer_fetched_at_write_is_not_linked(world: World) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a")

    async def downgrade() -> None:  # no write path does this: the write checks it anyway
        await world.execute(
            "UPDATE asset_revisions SET crawl_status = 'failed', content_hash = NULL, "
            "reason = 'denied' WHERE id = %s",
            revision,
        )

    adapter = Adapter()
    adapter.hook = downgrade
    await world.run(source, adapter)
    assert await world.links() == {}


class TooBig(Adapter):
    async def extract(self, request: ExtractionRequest) -> Document | ExtractionFailure:
        raise DocumentTooLarge("synthetic")


@pytest.mark.parametrize(
    ("content", "reason"),
    [(f"fail {reason}".encode(), reason) for reason in ADAPTER_REASONS]
    + [
        (b"fault raise", "extractor_error"),
        (b"fault hang", "timeout"),
        (b"fault invalid", "invalid_output"),
        (b"too big", "output_too_large"),
    ],
)
async def test_every_failure_is_a_record_and_the_job_succeeds(
    world: World, monkeypatch: pytest.MonkeyPatch, content: bytes, reason: str
) -> None:
    monkeypatch.setattr(extract_job, "EXTRACT_TIMEOUT", 0.05)
    source = await world.source()
    _, revision = await world.add(source, "a", content)
    await world.run(source, TooBig() if reason == "output_too_large" else Adapter())

    assert await world.links() == {revision: ("failed", reason, selection("fake@1", timeout_ms=50))}
    assert await world.rows("SELECT status, reason, result_hash FROM extractions") == [
        ("failed", reason, None)
    ]


def test_the_failure_cases_cover_the_guard_reasons() -> None:
    assert set(GUARD_REASONS) == {
        "extractor_error",
        "timeout",
        "invalid_output",
        "output_too_large",
    }


async def test_a_blob_over_the_limit_is_too_large_and_never_read(world: World) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a")
    world.settings = world.settings.model_copy(update={"max_item_bytes": 5})
    adapter = Adapter()
    await world.run(source, adapter)

    assert await world.links() == {
        revision: ("failed", "too_large", selection("fake@1", max_bytes=5))
    }
    assert world.store.gets == []
    assert adapter.calls == []


async def test_no_extractor_until_an_adapter_claims_the_essence(world: World) -> None:
    source = await world.source()
    _, none = await world.add(source, "none", media_type=None)
    _, bare = await world.add(source, "bare")
    await world.execute("UPDATE asset_revisions SET media_type = 'no essence' WHERE id = %s", bare)
    _, other = await world.add(source, "other", media_type=f"{OTHER}; charset=utf-8")
    await world.run(source, Adapter())
    nothing = ("no_extractor", None, "")
    assert await world.links() == {none: nothing, bare: nothing, other: nothing}
    assert await world.rows("SELECT count(*) FROM extractions") == [(0,)]

    before = await world.rows(SNAPSHOT)
    await world.run(source, Adapter())
    assert await world.rows(SNAPSHOT) == before

    await world.run(source, Adapter(), Adapter("second", essences=(OTHER,)))
    assert await world.links() == {
        none: nothing,
        bare: nothing,
        other: ("extracted", None, selection("second@1")),
    }
    assert await world.rows("SELECT media_type FROM extractions") == [(OTHER,)]


async def test_removing_the_adapter_returns_the_revision_to_no_extractor(world: World) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a")
    await world.run(source, Adapter())
    await world.run(source)
    assert await world.links() == {revision: ("no_extractor", None, "")}


async def test_a_new_version_re_extracts_only_its_essence(world: World) -> None:
    source = await world.source()
    _, plain = await world.add(source, "plain")
    _, other = await world.add(source, "other", media_type=OTHER)
    first, second = Adapter(), Adapter("second", essences=(OTHER,))
    await world.run(source, first, second)
    newer = Adapter(version="2")
    await world.run(source, newer, second)

    assert len(newer.calls) == 1
    assert len(second.calls) == 1
    assert await world.links() == {
        plain: ("extracted", None, selection("fake@2")),
        other: ("extracted", None, selection("second@1")),
    }
    assert await world.rows(
        "SELECT e.extractor_version FROM revision_extractions l "
        "JOIN extractions e ON e.id = l.extraction_id WHERE l.revision_id = %s",
        plain,
    ) == [("2",)]


async def test_the_first_document_wins_and_every_attempt_is_recorded(world: World) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a")
    primary, fallback = Adapter(fails="corrupt"), Adapter("second")
    await world.run(source, primary, fallback)

    assert await world.links() == {revision: ("extracted", None, selection("fake@1,second@1"))}
    assert await world.rows("SELECT extractor, status FROM extractions ORDER BY extractor") == [
        ("fake", "failed"),
        ("second", "extracted"),
    ]
    async with world.connect() as conn:
        record = await extraction_for(conn, revision)
    assert record is not None
    assert record.extractor == "second"

    _, again = await world.add(source, "b", document("a"))
    await world.run(source, primary, fallback)
    assert (await world.links())[again][0] == "extracted"
    assert len(primary.calls) == 1
    assert len(fallback.calls) == 1


async def test_a_winning_primary_stops_the_fallback(world: World) -> None:
    source = await world.source()
    await world.add(source, "a")
    primary, fallback = Adapter(), Adapter("second")
    await world.run(source, primary, fallback)
    assert len(primary.calls) == 1
    assert fallback.calls == []


async def test_when_every_candidate_fails_the_primary_reason_is_kept(world: World) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a")
    await world.run(
        source, Adapter(fails="unsupported_media_type"), Adapter("second", fails="corrupt")
    )

    expected = ("failed", "unsupported_media_type", selection("fake@1,second@1"))
    assert await world.links() == {revision: expected}
    assert await world.rows("SELECT count(*) FROM extractions") == [(2,)]


class Unavailable(Exception):
    pass


async def test_an_unreachable_store_fails_the_job_on_get(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await world.source()
    await world.add(source, "a")

    async def get(content_hash: str) -> bytes:
        raise ContentStoreUnavailable

    monkeypatch.setattr(world.store, "get", get)
    with pytest.raises(ContentStoreUnavailable) as caught:
        await world.run(source, Adapter())
    assert str(caught.value) == "content store unavailable"
    assert await world.links() == {}
    assert await world.rows("SELECT count(*) FROM extractions") == [(0,)]


async def test_an_unreachable_store_fails_the_job_on_put(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await world.source()
    await world.add(source, "a")

    async def put(data: bytes, media_type: str) -> BlobRef:
        raise ContentStoreUnavailable

    monkeypatch.setattr(world.store, "put", put)
    with pytest.raises(ContentStoreUnavailable):
        await world.run(source, Adapter())
    assert await world.links() == {}


async def test_a_missing_source_blob_fails_the_job(world: World) -> None:
    source = await world.source()
    await world.add(source, "a")
    [(content_hash,)] = await world.rows("SELECT content_hash FROM asset_revisions")
    await world.store.delete(content_hash)

    with pytest.raises(BlobNotFound) as caught:
        await world.run(source, Adapter())
    assert str(caught.value) == "blob not found"
    assert await world.links() == {}


async def test_a_disabled_or_missing_source_is_nothing_to_do(world: World) -> None:
    source = await world.source(enabled=False)
    await world.add(source, "a")
    adapter = Adapter()
    await world.run(source, adapter)
    await world.run(uuid4(), adapter)
    assert adapter.calls == []
    assert await world.links() == {}


async def test_a_refused_payload_is_an_invalid_job(world: World) -> None:
    handler = extract_job.build_handler(world.env, Extractors(()))
    with pytest.raises(InvalidJob):
        await handler(job(uuid4(), {"source_id": str(uuid4())}))


@pytest.mark.parametrize("stores", ["a new result", "a reused result"])
async def test_at_most_two_connections_at_once(world: World, stores: str) -> None:
    source = await world.source()
    await world.add(source, "a", document("same"))
    if stores == "a reused result":
        await world.run(source, Adapter())
        await world.add(source, "b", document("same"))
    world.connect.peak = 0
    await world.run(source, Adapter())
    assert world.connect.peak == (2 if stores == "a new result" else 1)
    assert world.connect.open == 0


async def test_no_transaction_is_open_while_an_adapter_runs(world: World) -> None:
    source = await world.source()
    await world.add(source, "a")
    idle: list[tuple[int]] = []

    async def look() -> None:
        idle.extend(
            await world.rows(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND pid <> pg_backend_pid() AND state = 'idle in transaction'"
            )
        )

    adapter = Adapter()
    adapter.hook = look
    await world.run(source, adapter)
    assert idle == [(0,)]


async def test_the_job_is_registered_after_a_run(world: World) -> None:
    env = world.env
    env = type(env)(env.settings, env.connect, FakeContentStore(env.connect), env.clock)
    world.connect.peak = 0
    async with contextlib.AsyncExitStack() as resources:
        entries = await registry.job_handlers(env, resources)
    [entry] = [e for e in entries if e.kind == "extract"]
    assert entry.after == job_registry.AFTER_RUN
    assert "extract" in job_registry.build(engine.handlers(env), entries).after_run
    assert world.connect.peak == 0


# --- M07-9: the job encodes off the event loop ---------------------------------------------------


class Built(Adapter):
    """Answers with a document built before."""

    def __init__(self, document: Document) -> None:
        super().__init__()
        self.document = document

    async def extract(self, request: ExtractionRequest) -> Document:
        return self.document


async def test_the_job_leaves_the_loop_free_while_it_encodes(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a")
    turns = Turns()
    taken = turns.during(monkeypatch, extract_job, "encode")
    async with turns.ticking():
        await world.run(source, Built(bound_document()))
    assert len(taken) == 1
    assert taken[0] >= 100
    assert (await world.links())[revision][0] == "extracted"


@pytest.mark.parametrize("module", [extractor_guard, extract_job], ids=["rebuild", "store"])
async def test_a_job_cancelled_while_encoding_writes_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch, module: ModuleType
) -> None:
    source = await world.source()
    await world.add(source, "a")
    held = Held(monkeypatch, module, "encode")
    await held.cancel(asyncio.create_task(world.run(source, Adapter())))
    assert await world.links() == {}
    assert await world.rows("SELECT count(*) FROM extractions") == [(0,)]
