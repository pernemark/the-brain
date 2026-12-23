"""Revisions the extract job sets aside, and lost results made again (M07-10 criteria 2 to 13), on
a real database with fake adapters and the fake content store."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest

from brain.core import engine_pipeline, job_registry, jobs, worker
from brain.core.content_store import BlobRef, ContentStoreUnavailable
from brain.core.job_registry import AFTER_RUN, JobHandler
from brain.core.job_types import Job
from brain.extraction import extract_job, extraction_store
from brain.extraction.document import Document
from brain.extraction.errors import ExtractorUnavailable
from brain.extraction.extractor import ExtractionRequest, Extractors
from brain.extraction.records import extraction_for, load_document
from brain.extraction.result import ExtractionFailure
from tests.extraction.job_support import OTHER, Adapter, World, document, selection
from tests.extraction.tika_inputs import PDF
from tests.extraction.tika_support import ENDPOINT, FakeTika

pytestmark = pytest.mark.anyio

COMMANDS = Path(__file__).resolve().parents[2] / "docs" / "developer-commands.md"
SNAPSHOT = (
    "SELECT 'e', id::text, created_at::text FROM extractions UNION ALL "
    "SELECT 'l', revision_id::text, updated_at::text FROM revision_extractions UNION ALL "
    "SELECT 's', revision_id::text, last_at::text FROM extraction_stalls ORDER BY 1, 2"
)
RECORDS = "SELECT * FROM extractions ORDER BY id"
TIMES = "SELECT first_at, last_at FROM extraction_stalls"


class Flaky(Adapter):
    """Raises ``ExtractorUnavailable`` for every content while ``down``, or for those in
    ``poison``."""

    def __init__(self, name: str = "fake", version: str = "1", **kwargs: Any) -> None:
        super().__init__(name, version, **kwargs)
        self.down = False
        self.poison: set[bytes] = set()

    async def extract(self, request: ExtractionRequest) -> Document | ExtractionFailure:
        answer = await super().extract(request)
        if self.down or request.content in self.poison:
            raise ExtractorUnavailable
        return answer


def down(name: str = "fake", **kwargs: Any) -> Flaky:
    adapter = Flaky(name, **kwargs)
    adapter.down = True
    return adapter


class Changed(Adapter):
    """The same name and version, with another output."""

    async def extract(self, request: ExtractionRequest) -> Document | ExtractionFailure:
        self.calls.append(request.content)
        return await Adapter().extract(ExtractionRequest(document("other"), request.media_type))


async def three(world: World, source: UUID) -> list[tuple[UUID, bytes]]:
    """Three revisions with their contents, by revision id."""
    made = []
    for name in "abc":
        _, revision = await world.add(source, name)
        made.append((revision, document(name)))
    return sorted(made)


async def blob_of(world: World, revision: UUID) -> str:
    [(found,)] = await world.rows(
        "SELECT content_hash FROM asset_revisions WHERE id = %s", revision
    )
    return str(found)


async def loaded(world: World, revision: UUID) -> tuple[UUID | None, Document | None]:
    async with world.connect() as conn:
        record = await extraction_for(conn, revision)
    assert record is not None
    return record.extraction_id, await load_document(world.store, record)


async def lose(world: World, revision: UUID) -> str:
    """Delete the result blob the revision links; return its hash."""
    async with world.connect() as conn:
        record = await extraction_for(conn, revision)
    assert record is not None
    assert record.result_hash is not None
    await world.store.delete(record.result_hash)
    return record.result_hash


def listing() -> str:
    """The operator's query, read from the commands file."""
    section = COMMANDS.read_text(encoding="utf-8").split("## Extraction stalls", 1)[1]
    found = re.search(r"```sql\n(.*?)```", section.split("\n## ", 1)[0], re.DOTALL)
    assert found is not None
    return found.group(1)


# --- criterion 2: a source blob that is gone or damaged ------------------------------------------


@pytest.mark.parametrize("reason", ["blob_missing", "blob_damaged"])
async def test_a_lost_source_blob_sets_its_revision_aside(world: World, reason: str) -> None:
    source = await world.source()
    (first, _), (middle, content), (last, _) = await three(world, source)
    content_hash = await blob_of(world, middle)
    if reason == "blob_missing":
        await world.store.delete(content_hash)
    else:
        world.store.overwrite(content_hash, b"damaged")

    await world.run(source, Adapter())  # completes: no retry within minutes helps
    assert set(await world.links()) == {first, last}
    assert await world.stalls() == {middle: (reason, None, 1)}
    [(first_at, last_at)] = await world.rows(TIMES)

    await world.run(source, Adapter())
    assert await world.stalls() == {middle: (reason, None, 2)}
    [(again_first, again_last)] = await world.rows(TIMES)
    assert again_first == first_at
    assert again_last > last_at

    await world.store.put(content, "text/plain")
    await world.run(source, Adapter())
    assert set(await world.links()) == {first, middle, last}
    assert await world.stalls() == {}


# --- criterion 4: the followers run --------------------------------------------------------------


async def work(world: World, source: UUID, adapter: Adapter) -> list[tuple[int, int]]:
    """Run the worker with ``extract`` and a follower until the follower ran; return, each time
    the jobs were looked at, the extract job's attempts and the number of follower jobs."""
    followed: list[Job] = []
    stop = asyncio.Event()

    async def follow(job: Job) -> None:
        followed.append(job)
        stop.set()

    registry = job_registry.build(
        {},
        [
            JobHandler(
                "extract",
                extract_job.build_handler(world.env, Extractors((adapter,))),
                AFTER_RUN,
            ),
            JobHandler("index", follow, "extract"),
        ],
    )
    payload = {"source_id": str(source), "run_id": str(uuid4())}
    async with world.connect() as conn:
        await jobs.enqueue(conn, "extract", payload, f"x-{uuid4()}", max_attempts=5)
    task = asyncio.create_task(
        worker.run(
            world.connect,
            registry.handlers,
            stop,
            poll_seconds=0.01,
            on_complete=engine_pipeline.followers_hook(registry, lambda: datetime.now(UTC)),
        )
    )
    seen: list[tuple[int, int]] = []
    async with asyncio.timeout(60):
        while not stop.is_set():
            [row] = await world.rows(
                "SELECT attempts, (SELECT count(*) FROM jobs WHERE kind = 'index') "
                "FROM jobs WHERE kind = 'extract'"
            )
            seen.append((row[0], row[1]))
            await world.execute("UPDATE jobs SET run_after = now() WHERE state = 'failed'")
            await asyncio.sleep(0.02)
        await task
    assert len(followed) == 1
    return seen


async def test_a_blob_stall_lets_the_follower_run_in_the_same_run(world: World) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a")
    await world.store.delete(await blob_of(world, revision))
    await work(world, source, Adapter())
    assert await world.rows("SELECT attempts, state FROM jobs WHERE kind = 'extract'") == [
        (1, "succeeded")
    ]


async def test_a_young_service_stall_gets_its_follower_with_the_last_attempt(
    world: World,
) -> None:
    source = await world.source()
    await world.add(source, "a")
    seen = await work(world, source, down())
    assert not [1 for attempts, followers in seen if followers and attempts < 5]
    assert await world.rows("SELECT attempts, state FROM jobs WHERE kind = 'extract'") == [
        (5, "succeeded")
    ]


# --- criteria 5 and 6: outages -------------------------------------------------------------------


async def test_an_outage_costs_three_attempts_a_run_and_records_nothing(world: World) -> None:
    source = await world.source()
    made = [(await world.add(source, f"p{n}"))[1] for n in range(10)]
    _, healthy = await world.add(source, "h", media_type=OTHER)
    contents = {await blob_of(world, revision) for revision in made}
    broken, other = down(), Adapter("second", essences=(OTHER,))

    with pytest.raises(ExtractorUnavailable):
        await world.run(source, broken, other)
    assert len(broken.calls) == 3
    assert len([h for h in world.store.gets if h in contents]) == 3
    assert set(await world.links()) == {healthy}

    for attempt in range(2, 6):
        broken.calls.clear()
        if attempt < 5:
            with pytest.raises(ExtractorUnavailable):
                await world.run(source, broken, other, attempts=attempt)
        else:
            await world.run(source, broken, other, attempts=attempt)
        assert len(broken.calls) == 3
    assert await world.rows("SELECT count(*) FROM extractions") == [(1,)]
    assert set(await world.links()) == {healthy}

    broken.down = False
    await world.run(source, broken, other)
    assert set(await world.links()) == {healthy, *made}
    assert await world.stalls() == {}


async def test_documents_that_always_fail_cannot_starve_the_rest(world: World) -> None:
    source = await world.source()
    made = []
    for n in range(7):
        _, revision = await world.add(source, f"d{n}")
        made.append((revision, document(f"d{n}")))
    made.sort()
    adapter = Flaky()
    adapter.poison = {content for _, content in made[:4]}

    for _ in range(2):
        with pytest.raises(ExtractorUnavailable):
            await world.run(source, adapter)
    assert set(await world.links()) == {revision for revision, _ in made[4:]}


async def test_an_answer_between_failures_keeps_the_adapter_in_use(world: World) -> None:
    source = await world.source()
    made = []
    for n in range(9):
        _, revision = await world.add(source, f"d{n}")
        made.append((revision, document(f"d{n}")))
    made.sort()
    adapter = Flaky()
    adapter.poison = {content for n, (_, content) in enumerate(made) if n % 3 != 2}

    with pytest.raises(ExtractorUnavailable):
        await world.run(source, adapter)
    assert len(adapter.calls) == 9
    assert set(await world.links()) == {revision for revision, _ in made[2::3]}


async def test_the_oldest_stall_is_tried_first(world: World) -> None:
    source = await world.source()
    made = []
    for n in range(4):
        _, revision = await world.add(source, f"d{n}")
        made.append((revision, document(f"d{n}")))
    made.sort()
    adapter = Flaky()
    adapter.poison = {content for _, content in made}
    with pytest.raises(ExtractorUnavailable):
        await world.run(source, adapter)  # three are tried; the fourth is skipped
    for revision, age in zip([r for r, _ in made[:3]], (1, 3, 2), strict=True):
        await world.execute(
            "UPDATE extraction_stalls SET last_at = now() - make_interval(hours => %s) "
            "WHERE revision_id = %s",
            age,
            revision,
        )
    adapter.poison, adapter.calls = set(), []
    await world.run(source, adapter)
    order = [made[n][1] for n in (3, 1, 2, 0)]  # never stalled, then oldest first
    assert adapter.calls == order


async def test_a_skipped_revision_is_young_only_with_a_young_stall(world: World) -> None:
    source = await world.source()
    for n in range(4):
        await world.add(source, f"d{n}")
    adapter = down()
    with pytest.raises(ExtractorUnavailable):
        await world.run(source, adapter)
    # Old stalls for the three tried, none for the fourth: the fourth is tried next, and is young.
    await world.execute("UPDATE extraction_stalls SET attempts = 9")
    with pytest.raises(ExtractorUnavailable):
        await world.run(source, adapter)
    await world.execute("UPDATE extraction_stalls SET attempts = 9")
    await world.run(source, adapter)  # every stall is old: the job completes


@pytest.mark.parametrize("young", [True, False], ids=["young", "old"])
async def test_a_revision_the_outage_stop_skips_counts_as_young(world: World, young: bool) -> None:
    """Three old stalls are tried first and stop the adapter; only the skipped one can be young."""
    source = await world.source()
    made = []
    for n in range(4):
        _, revision = await world.add(source, f"d{n}")
        made.append(revision)
    adapter = down()
    for _ in range(2):  # the fourth is skipped by the first run and stalled by the second
        with pytest.raises(ExtractorUnavailable):
            await world.run(source, adapter)
    *old, skipped = made
    await world.execute(
        "UPDATE extraction_stalls SET attempts = 9, last_at = now() - make_interval(hours => 1)"
    )
    await world.execute(
        "UPDATE extraction_stalls SET attempts = %s, last_at = now() WHERE revision_id = %s",
        1 if young else 9,
        skipped,
    )
    before = (await world.stalls())[skipped]
    adapter.calls.clear()

    if young:
        with pytest.raises(ExtractorUnavailable):
            await world.run(source, adapter)
    else:
        await world.run(source, adapter)
    assert len(adapter.calls) == len(old)
    assert (await world.stalls())[skipped] == before


# --- criterion 7: no fallback on an outage -------------------------------------------------------


async def test_an_outage_is_not_a_reason_to_try_the_fallback(world: World) -> None:
    source = await world.source()
    await world.add(source, "a")
    primary, fallback = down(), Adapter("second")
    with pytest.raises(ExtractorUnavailable):
        await world.run(source, primary, fallback)
    assert fallback.calls == []
    assert await world.links() == {}


async def test_the_record_made_before_an_outage_is_reused(world: World) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a")
    primary, fallback = Adapter(fails="corrupt"), down("second")
    with pytest.raises(ExtractorUnavailable):
        await world.run(source, primary, fallback)
    assert await world.stalls() == {revision: ("service_unavailable", "second", 1)}
    fallback.down = False
    await world.run(source, primary, fallback)
    assert len(primary.calls) == 1
    assert (await world.links())[revision][0] == "extracted"
    assert await world.stalls() == {}


# --- criterion 8: what still fails at once --------------------------------------------------------


@pytest.mark.parametrize("fault", ["get", "put", "database"])
async def test_a_store_or_database_failure_fails_the_job_without_a_stall(
    world: World, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    source = await world.source()
    await world.add(source, "a")

    async def get(content_hash: str) -> bytes:
        raise ContentStoreUnavailable

    async def put(data: bytes, media_type: str) -> BlobRef:
        raise ContentStoreUnavailable

    async def find(*args: object) -> None:
        raise psycopg.OperationalError("synthetic")

    expected: type[Exception] = ContentStoreUnavailable
    if fault == "get":
        monkeypatch.setattr(world.store, "get", get)
    elif fault == "put":
        monkeypatch.setattr(world.store, "put", put)
    else:
        monkeypatch.setattr(extraction_store, "find", find)
        expected = psycopg.OperationalError
    with pytest.raises(expected):
        await world.run(source, Adapter())
    assert await world.stalls() == {}
    assert await world.links() == {}


# --- criterion 9: the row's life ------------------------------------------------------------------


async def test_another_selection_counts_from_one_again(world: World) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a")
    for attempts in (1, 2):
        with pytest.raises(ExtractorUnavailable):
            await world.run(source, down())
        assert (await world.stalls())[revision][2] == attempts
    [(first_at, _)] = await world.rows(TIMES)
    with pytest.raises(ExtractorUnavailable):
        await world.run(source, down(version="2"))
    assert (await world.stalls())[revision][2] == 1
    [(again, _)] = await world.rows(TIMES)
    assert again > first_at


@pytest.mark.parametrize("change", ["deleted", "new revision"])
async def test_a_stall_goes_with_its_current_revision(world: World, change: str) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a")
    with pytest.raises(ExtractorUnavailable):
        await world.run(source, down())
    if change == "deleted":
        await world.delete(source, "a")
    else:
        await world.add(source, "a", document("new"), kind="changed")
    await world.run(source, Adapter())
    assert revision not in await world.stalls()
    assert await world.stalls() == {}


async def test_a_stall_is_not_written_for_a_revision_that_stopped_being_current(
    world: World,
) -> None:
    source = await world.source()
    await world.add(source, "a")

    async def delete() -> None:
        await world.delete(source, "a")

    adapter = down()
    adapter.hook = delete
    await world.run(source, adapter)  # nothing young was written
    assert await world.stalls() == {}


async def test_a_selection_that_went_back_needs_no_adapter(world: World) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a")
    await world.run(source, Adapter())
    before = await world.rows("SELECT * FROM revision_extractions")
    with pytest.raises(ExtractorUnavailable):
        await world.run(source, down(version="2"))
    old = await loaded(world, revision)  # the older link stays readable
    assert old[1] is not None

    again = Adapter()
    await world.run(source, again)
    assert await world.stalls() == {}
    assert again.calls == []
    assert await world.rows("SELECT * FROM revision_extractions") == before


# --- criterion 10: lost results -------------------------------------------------------------------


async def extracted(world: World) -> tuple[UUID, UUID]:
    source = await world.source()
    _, revision = await world.add(source, "a")
    await world.run(source, Adapter())
    return source, revision


async def test_a_lost_result_is_made_again(world: World) -> None:
    source, revision = await extracted(world)
    before = await loaded(world, revision)
    rows = await world.rows(RECORDS)
    await lose(world, revision)
    assert (await loaded(world, revision))[1] is None

    adapter = Adapter()
    await world.run(source, adapter)
    assert len(adapter.calls) == 1
    assert await loaded(world, revision) == before
    assert await world.rows(RECORDS) == rows
    assert await world.stalls() == {}

    snapshot = await world.rows(SNAPSHOT)
    world.store.gets.clear()
    await world.run(source, adapter)  # nothing lost
    assert len(adapter.calls) == 1
    assert world.store.gets == []
    assert await world.rows(SNAPSHOT) == snapshot


async def test_a_link_without_a_result_is_not_lost(world: World) -> None:
    source = await world.source()
    await world.add(source, "failed")
    await world.add(source, "none", media_type=None)
    adapter = Adapter(fails="corrupt")
    await world.run(source, adapter)
    assert sorted(row[0] for row in (await world.links()).values()) == ["failed", "no_extractor"]
    snapshot = await world.rows(SNAPSHOT)

    world.store.gets.clear()
    await world.run(source, adapter)
    assert await world.rows(SNAPSHOT) == snapshot
    assert len(adapter.calls) == 1
    assert world.store.gets == []


@pytest.mark.parametrize("cause", ["changed", "limit", "blob", "service", "failure"])
async def test_a_result_that_cannot_be_made_again_is_a_stall(world: World, cause: str) -> None:
    source, revision = await extracted(world)
    before = await loaded(world, revision)
    rows = await world.rows(RECORDS)
    links = await world.rows("SELECT * FROM revision_extractions")
    lost = await lose(world, revision)
    content_hash = await blob_of(world, revision)
    settings = world.settings
    adapter: Adapter = Adapter()
    expected: tuple[str, str | None, int] = ("result_not_reproduced", None, 1)
    if cause == "changed":
        adapter = Changed()
    elif cause == "failure":
        adapter = Adapter(fails="corrupt")
    elif cause == "limit":
        world.settings = settings.model_copy(update={"max_item_bytes": 5})
    elif cause == "blob":
        await world.store.delete(content_hash)
        expected = ("blob_missing", None, 1)
    else:
        adapter = down()
        expected = ("service_unavailable", "fake", 1)
    world.store.gets.clear()

    if cause == "service":
        with pytest.raises(ExtractorUnavailable):
            await world.run(source, adapter)
    else:
        await world.run(source, adapter)
    assert await world.stalls() == {revision: expected}
    assert not await world.store.exists(lost)
    assert await world.rows(RECORDS) == rows
    assert await world.rows("SELECT * FROM revision_extractions") == links
    if cause == "limit":
        assert adapter.calls == []
        assert world.store.gets == []

    world.settings = settings
    if cause == "blob":
        await world.store.put(document("a"), "text/plain")
    await world.run(source, Adapter())
    assert await loaded(world, revision) == before
    assert await world.stalls() == {}
    assert await world.rows(listing()) == []


async def test_a_result_shared_by_two_revisions_is_repaired_once(world: World) -> None:
    source = await world.source()
    _, one = await world.add(source, "a", document("same"))
    _, two = await world.add(source, "b", document("same"))
    await world.run(source, Adapter())
    await lose(world, one)
    with pytest.raises(ExtractorUnavailable):
        await world.run(source, down())
    assert set(await world.stalls()) == {one, two}

    adapter = Adapter()
    await world.run(source, adapter)
    assert len(adapter.calls) == 1
    assert await world.stalls() == {}
    assert (await loaded(world, two))[1] is not None


async def test_a_new_selection_that_wins_leaves_the_lost_result_alone(world: World) -> None:
    """The ordinary walk runs first: repair applies only to a record it would reuse."""
    source = await world.source()
    _, revision = await world.add(source, "a")
    await world.run(source, Adapter(fails="corrupt"), Adapter("second"))
    lost = await lose(world, revision)
    newer, fallback = Adapter(version="2"), Adapter("second")
    await world.run(source, newer, fallback)
    assert len(newer.calls) == 1
    assert fallback.calls == []
    assert not await world.store.exists(lost)
    assert (await loaded(world, revision))[1] is not None
    assert await world.stalls() == {}


async def test_a_new_selection_that_reuses_the_record_repairs_it(world: World) -> None:
    source, revision = await extracted(world)
    before = await loaded(world, revision)
    await lose(world, revision)
    primary, fallback = Adapter(), Adapter("second")
    await world.run(source, primary, fallback)
    assert len(primary.calls) == 1
    assert fallback.calls == []
    assert await loaded(world, revision) == before
    assert (await world.links())[revision][2] == selection("fake@1,second@1")


# --- criterion 11: what is logged -----------------------------------------------------------------


async def test_a_stall_says_nothing_but_its_revision_reason_and_count(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    source = await world.source()
    await world.add(source, "path-canary", b"content-canary", media_type=PDF)
    _, gone = await world.add(source, "title-canary")
    await world.store.delete(await blob_of(world, gone))
    tika = FakeTika()
    tika.fails = httpx.ConnectError("exception-canary")

    with pytest.raises(ExtractorUnavailable) as caught:
        await world.run(source, tika.adapter(), Adapter())
    stalled = [r for r in caplog.records if r.getMessage() == "extraction_stalled"]
    assert len(stalled) == 2
    for record in stalled:
        assert record.levelno == logging.WARNING
        assert set(vars(record)["fields"]) == {"revision_id", "reason", "attempts"}
    rows = await world.rows("SELECT * FROM extraction_stalls")
    records = json.dumps([vars(r) for r in caplog.records], default=str)
    said = f"{records} {rows} {caught.value!r} {caught.value}"
    canaries = ("content-canary", "path-canary", "title-canary", ENDPOINT, "exception-canary")
    assert not [canary for canary in canaries if canary in said]


# --- criterion 12: the operator's query -----------------------------------------------------------


async def test_the_operators_query_lists_stalls_of_live_current_revisions(world: World) -> None:
    source = await world.source()
    made = {}
    for name in ("path-kept", "path-deleted", "path-old"):
        _, made[name] = await world.add(source, name)
    with pytest.raises(ExtractorUnavailable):
        await world.run(source, down())
    await world.delete(source, "path-deleted")
    await world.add(source, "path-old", document("new"), kind="changed")

    async with world.connect() as conn:
        cursor = await conn.execute(listing().encode())
        found = await cursor.fetchall()
        assert cursor.description is not None
        columns = [column.name for column in cursor.description]
    assert columns == [
        "source_id",
        "source",
        "revision_id",
        "reason",
        "extractor",
        "attempts",
        "first_at",
        "last_at",
    ]
    assert [row[2] for row in found] == [made["path-kept"]]
    assert "path-" not in str(found)


# --- criterion 13: connections -------------------------------------------------------------------


@pytest.mark.parametrize("path", ["stall", "repair"])
async def test_the_stall_and_repair_paths_hold_no_transaction(world: World, path: str) -> None:
    source, revision = await extracted(world)
    if path == "repair":
        await lose(world, revision)
    else:
        await world.add(source, "b")
    idle: list[tuple[int]] = []

    async def look() -> None:
        idle.extend(
            await world.rows(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND pid <> pg_backend_pid() AND state = 'idle in transaction'"
            )
        )

    adapter = down() if path == "stall" else Adapter()
    adapter.hook = look
    world.connect.peak = 0
    if path == "stall":
        with pytest.raises(ExtractorUnavailable):
            await world.run(source, adapter)
    else:
        await world.run(source, adapter)
    assert idle == [(0,)]
    assert world.connect.peak == 2  # `look` and the put open the second one
    assert world.connect.open == 0
