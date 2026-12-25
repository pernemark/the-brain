"""The ``code_index`` job counts and logs what the indexer took and Zoekt does not serve, notes an
archive that still waits, and archives the same files again once a day only (M08-31 criteria 1 and
2; with the real Zoekt and its indexer 6). Real PostgreSQL, Git mirrors and spool, else a scripted
Zoekt; synthetic data only."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

import httpx
import pytest

from brain.core.git_mirror import Mirror
from brain.search import code_index_job
from brain.search.search_errors import SpoolFailed
from brain.search.zoekt_client import ZoektClient
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.code_support import CodeWorld
from tests.search.test_code_index_unchanged import (
    FILES,
    OLD,
    changed_file,
    indexed,
    lost_row,
    run,
    take,
)
from tests.search.test_code_index_unchanged import zoekt as serving

pytestmark = pytest.mark.anyio

MESSAGE = "code index: an archive was taken and is not served"
Fields = list[dict[str, Any]]


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The blobs that the jobs read."""
    found: list[str] = []
    blob = Mirror.blob

    async def read(mirror: Mirror, sha: str, **values: Any) -> bytes:
        found.append(sha)
        return await blob(mirror, sha, **values)

    monkeypatch.setattr(Mirror, "blob", read)
    return found


def warned(caplog: pytest.LogCaptureFixture) -> Fields:
    """The fields of each warning of the jobs since the last look."""
    found = [each for each in caplog.records if each.name == "brain.search.code_index_job"]
    assert {(each.levelno, each.getMessage()) for each in found} <= {(logging.WARNING, MESSAGE)}
    fields: Fields = [vars(each)["fields"] for each in found]
    caplog.clear()
    return fields


def fields(source: UUID, unserved: int) -> Fields:
    return [{"source_id": str(source), "repo_key": "r1", "unserved": unserved}]


async def noted(code: CodeWorld, source: UUID) -> tuple[int, bool]:
    """``unserved`` and ``waited`` of the newest manifest."""
    rows = await code.rows(
        "SELECT unserved, waited FROM code_index_snapshots WHERE source_id = %s "
        "ORDER BY created_at DESC LIMIT 1",
        source,
    )
    return int(rows[0][0]), bool(rows[0][1])


async def given(code: CodeWorld, source: UUID) -> Any:
    """When the newest archive was given."""
    return (
        await code.rows(
            "SELECT max(created_at) FROM code_index_snapshots WHERE source_id = %s", source
        )
    )[0][0]


async def back(code: CodeWorld, source: UUID, interval: str) -> None:
    await code.execute(
        "UPDATE code_index_snapshots SET created_at = created_at - %s::interval "
        "WHERE source_id = %s",
        interval,
        source,
    )


async def paused(code: CodeWorld) -> tuple[UUID, str]:
    """A repository that two jobs in a row found taken and not served."""
    source, snapshot, _ = await indexed(code)
    for _ in range(2):
        await run(code, source)
        take(code, source)
    assert await noted(code, source) == (2, False)
    return source, snapshot


@pytest.mark.parametrize("served", [None, OLD], ids=["nothing", "an older snapshot"])
async def test_what_the_indexer_took_and_zoekt_lacks_is_counted(
    code: CodeWorld, reads: list[str], caplog: pytest.LogCaptureFixture, served: str | None
) -> None:
    """Mutations: not counted; no pause; the count stands still in the pause; not set back."""
    source, snapshot, held = await indexed(code)
    assert await noted(code, source) == (0, False)
    assert warned(caplog) == []
    at = None if served is None else {"r1": [served]}

    await run(code, source, serving(source, at))
    assert code.requests(source) == [f"r1.{snapshot}.tar"]
    assert await noted(code, source) == (1, False)
    assert warned(caplog) == fields(source, 1)
    take(code, source)

    last = await given(code, source)
    reads.clear()
    for number in (2, 3, 4):
        await run(code, source, serving(source, at))
        assert code.requests(source) == []
        assert await noted(code, source) == (number, False)
        assert warned(caplog) == fields(source, number)
    assert await given(code, source) == last

    await run(code, source, serving(source, {"r1": [snapshot]}, held))
    assert await noted(code, source) == (0, False)
    assert warned(caplog) == []
    assert code.requests(source) == []
    assert reads == []


async def test_an_archive_that_waits_is_noted_and_not_counted(
    code: CodeWorld, caplog: pytest.LogCaptureFixture
) -> None:
    """Mutations: counted while the request waits; the note lost when a newer archive is given."""
    source, snapshot, _ = await indexed(code)
    await run(code, source)  # it gives the archive again, and found none waiting
    assert await noted(code, source) == (1, False)
    warned(caplog)
    for _ in range(2):
        await run(code, source)
        assert await noted(code, source) == (1, True)
    assert code.requests(source) == [f"r1.{snapshot}.tar"]

    await changed_file(code, source)
    await run(code, source)
    newer = await code.newest(source, 1)
    assert newer != snapshot
    assert code.requests(source) == [f"r1.{newer}.tar"]
    assert await noted(code, source) == (0, True)
    assert warned(caplog) == []

    take(code, source)
    await run(code, source, serving(source, {"r1": [str(newer)]}))
    assert await noted(code, source) == (0, False)
    assert warned(caplog) == []


async def test_a_request_that_the_indexer_ends_while_the_job_looks(code: CodeWorld) -> None:
    """Zoekt answers without it, and then it is gone from the spool: it was at work, not lost.
    Mutation: Zoekt is read before the spool."""
    source, snapshot, _ = await indexed(code)
    await run(code, source)
    assert await noted(code, source) == (1, False)

    def handle(request: httpx.Request) -> httpx.Response:
        take(code, source)
        return httpx.Response(200, json=c.listing({}))

    await run(code, source, q.Tapped(handle))
    assert await noted(code, source) == (1, True)
    assert await code.newest(source, 1) == snapshot


async def test_a_shard_beside_an_older_one_is_served(
    code: CodeWorld, caplog: pytest.LogCaptureFixture
) -> None:
    source, snapshot, held = await indexed(code)
    await run(code, source, serving(source, {"r1": [snapshot, OLD]}, held))
    assert code.requests(source) == [f"r1.{snapshot}.tar"]  # the older one has to go
    assert await noted(code, source) == (0, False)
    assert warned(caplog) == []


async def test_a_shard_that_is_not_whole_is_repaired_and_not_counted(
    code: CodeWorld, caplog: pytest.LogCaptureFixture
) -> None:
    source, snapshot, held = await indexed(code)
    await run(code, source, serving(source, {"r1": [snapshot]}, held - 1))
    assert code.requests(source) == [f"r1.{snapshot}.tar"]
    assert await noted(code, source) == (0, False)
    assert warned(caplog) == []


async def test_a_newer_archive_begins_anew(code: CodeWorld) -> None:
    """Also one of files that the repository had before, whose snapshot still has its count."""
    source, snapshot = await paused(code)
    await lost_row(code, source)
    await run(code, source)
    assert await code.newest(source, 1) != snapshot
    assert await noted(code, source) == (0, False)
    held = "SELECT unserved FROM code_index_snapshots WHERE source_id = %s AND snapshot = %s"
    assert await code.rows(held, source, snapshot) == [(3,)]
    take(code, source)
    await code.add(source, 1, b"a.txt", FILES[b"a.txt"])
    await run(code, source)
    assert await code.newest(source, 1) == snapshot
    assert code.requests(source) == [f"r1.{snapshot}.tar"]
    assert await noted(code, source) == (0, False)


@pytest.mark.parametrize(
    ("ago", "again"), [("23 hours 30 minutes", False), ("24 hours 1 minute", True)]
)
async def test_the_same_files_are_archived_again_once_a_day(
    code: CodeWorld, ago: str, again: bool
) -> None:
    source, snapshot = await paused(code)
    await back(code, source, ago)
    before = await given(code, source)
    await run(code, source)
    assert code.requests(source) == ([f"r1.{snapshot}.tar"] if again else [])
    assert (await given(code, source) > before) is again
    assert await noted(code, source) == (3, False)
    take(code, source)
    await run(code, source)
    assert code.requests(source) == []
    assert await noted(code, source) == (4, False)


async def test_changed_files_are_archived_at_once(code: CodeWorld) -> None:
    """Mutation: the pause without the comparison of the files."""
    source, snapshot = await paused(code)
    await changed_file(code, source)
    await run(code, source)
    newer = await code.newest(source, 1)
    assert newer != snapshot
    assert code.requests(source) == [f"r1.{newer}.tar"]
    assert await noted(code, source) == (0, False)


async def test_a_job_that_is_tried_again_counts_once(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The first try fails before it gives the archive. Mutation: the count is kept without it, so
    the second try pauses a repository that got no archive."""
    source, snapshot, _ = await indexed(code)
    with monkeypatch.context() as patch:

        async def full(*args: Any) -> None:
            raise SpoolFailed

        patch.setattr(code_index_job, "write_archive", full)
        for _ in range(2):
            with pytest.raises(SpoolFailed):
                await run(code, source)
    assert await noted(code, source) == (0, False)
    assert warned(caplog) == []
    await run(code, source)
    assert code.requests(source) == [f"r1.{snapshot}.tar"]
    assert await noted(code, source) == (1, False)
    assert warned(caplog) == fields(source, 1)


async def test_a_reindex_does_not_wait(code: CodeWorld) -> None:
    source, snapshot = await paused(code)
    env = code.env()
    client = ZoektClient(env.settings, serving(source))
    try:
        await code_index_job.index_code(env, client, source, force=True)
    finally:
        await client.aclose()
    assert code.requests(source) == [f"r1.{snapshot}.tar"]
    assert await noted(code, source) == (3, False)


async def test_an_older_archive_is_replaced_at_once(code: CodeWorld) -> None:
    """Mutation: the pause while an older archive waits."""
    source, snapshot = await paused(code)
    (code.spool / f"brain-{source}-r1.{OLD}.tar").write_bytes(b"older")
    await run(code, source)
    assert code.requests(source) == [f"r1.{snapshot}.tar"]
    assert await noted(code, source) == (2, True)


async def test_each_repository_has_its_own_count(
    code: CodeWorld, caplog: pytest.LogCaptureFixture
) -> None:
    source, snapshot, held = await indexed(code)
    await code.repository(source, 2, {b"c.txt": b"gamma\n"})
    good: q.Tapped = serving(source, {"r1": [snapshot]}, held)
    await run(code, source, good)
    take(code, source)
    await run(code, source, serving(source, {"r1": [snapshot]}, held))
    rows = await code.rows(
        "SELECT repo_key, unserved FROM code_index_snapshots WHERE source_id = %s ORDER BY 1",
        source,
    )
    assert rows == [("r1", 0), ("r2", 1)]
    assert [each["repo_key"] for each in warned(caplog)] == ["r2"]


# --- criterion 6: the real Zoekt and its indexer -------------------------------------------------


async def test_an_archive_that_the_real_tool_cannot_take(
    zoekt: CodeWorld, caplog: pytest.LogCaptureFixture
) -> None:
    source = await zoekt.source()
    await zoekt.repository(source, 1, FILES)
    with zoekt.held_back():
        await zoekt.run(source)
        snapshot = await zoekt.newest(source, 1)
        assert zoekt.requests(source) == [f"r1.{snapshot}.tar"]
        request = zoekt.spool / f"{c.repository_name(source, 1)}.{snapshot}.tar"
        request.write_bytes(b"This is no archive.")
    await zoekt.until(source, {})  # the indexer has taken it, and serves nothing
    assert warned(caplog) == []

    with zoekt.held_back():
        await zoekt.run(source)
        assert zoekt.requests(source) == [f"r1.{snapshot}.tar"]
    assert await noted(zoekt, source) == (1, False)
    assert warned(caplog) == fields(source, 1)
    await zoekt.until(source, {"r1": str(snapshot)})

    with zoekt.held_back():
        await zoekt.run(source)
        assert zoekt.requests(source) == []
    assert await noted(zoekt, source) == (0, False)
    assert warned(caplog) == []
