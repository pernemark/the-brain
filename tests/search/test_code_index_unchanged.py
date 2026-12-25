"""The ``code_index`` job makes no archive for a repository that has not changed (M08-15 criteria
1 to 5 and 10). Real PostgreSQL and Git mirrors, a scripted Zoekt; synthetic data only."""

from __future__ import annotations

import tarfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from brain.core.git_mirror import Mirror
from brain.search import code_index_job
from brain.search import code_items_policy as items
from brain.search.code_archive import write_archive
from brain.search.code_spool import Spool
from brain.search.zoekt_client import ZoektClient
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.code_support import CodeWorld

pytestmark = pytest.mark.anyio

FILES = {b"a.txt": b"alpha\n", b"src/b.txt": b"beta\n"}
GONE = b"never pushed\n"
OLD = "0" * 64


@dataclass
class Seen:
    """What a job did beside its requests: the blobs it read and the archives it began, in
    order."""

    events: list[str]

    @property
    def reads(self) -> list[str]:
        return [event for event in self.events if event != "archive"]

    @property
    def archives(self) -> int:
        return self.events.count("archive")


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> Seen:
    found = Seen([])
    blob, write = Mirror.blob, write_archive

    async def read(mirror: Mirror, sha: str, **values: Any) -> bytes:
        found.events.append(sha)
        return await blob(mirror, sha, **values)

    async def archive(*args: Any) -> Any:
        found.events.append("archive")
        return await write(*args)

    monkeypatch.setattr(Mirror, "blob", read)
    monkeypatch.setattr(code_index_job, "write_archive", archive)
    return found


def zoekt(
    source: UUID, served: dict[str, list[str]] | None = None, files: int = 2, at: int | None = None
) -> q.Tapped:
    """A Zoekt that serves each repository at these versions, its shards holding ``files`` files,
    ``at`` of them at the version asked."""
    names = {f"brain-{source}-{key}": versions for key, versions in (served or {}).items()}

    def handle(request: httpx.Request) -> httpx.Response:
        count = files if b"branch:" not in request.content or at is None else at
        body = c.listing({name: versions[0] for name, versions in names.items()}, count)
        for entry, versions in zip(body["List"]["Repos"], names.values(), strict=True):
            entry["Repository"]["Branches"] = [{"Name": v, "Version": v} for v in versions]
        return httpx.Response(200, json=body)

    return q.Tapped(handle)


async def run(code: CodeWorld, source: UUID, transport: q.Tapped | None = None, **v: Any) -> None:
    await code.run(source, transport or zoekt(source), **v)


def take(code: CodeWorld, source: UUID) -> None:
    """Remove the pending requests, as the indexer does."""
    for name in code.requests(source):
        (code.spool / f"brain-{source}-{name}").unlink()


def archived(code: CodeWorld, source: UUID) -> list[str]:
    """The names in the one pending archive."""
    (name,) = code.requests(source)
    with tarfile.open(code.spool / f"brain-{source}-{name}") as archive:
        return archive.getnames()


async def indexed(
    code: CodeWorld,
    files: dict[bytes, bytes] | None = None,
    **values: Any,
) -> tuple[UUID, str, int]:
    """A repository the job has indexed, the request taken: its source, snapshot and number of
    files."""
    source = await code.source()
    await code.repository(source, 1, FILES if files is None else files)
    await run(code, source, **values)
    held = len(archived(code, source))
    take(code, source)
    snapshot = await code.newest(source, 1)
    assert snapshot is not None
    return source, snapshot, held


async def again(code: CodeWorld, source: UUID, snapshot: str, held: int, **v: Any) -> None:
    """The next job, with Zoekt serving all of ``snapshot``."""
    await run(code, source, zoekt(source, {"r1": [snapshot]}, held), **v)


async def forget_size(code: CodeWorld, asset: UUID) -> None:
    """Leave the file's current revision without a row in ``content_objects``."""
    await code.execute(
        "UPDATE asset_revisions r SET content_hash = %s FROM assets a "
        "WHERE r.id = a.current_revision_id AND a.id = %s",
        uuid4().hex * 2,
        asset,
    )


async def test_a_missing_blob_is_read_alone_until_it_arrives(code: CodeWorld, seen: Seen) -> None:
    source = await code.source()
    await code.repository(source, 1, FILES)
    await code.add(source, 1, b"gone.txt", GONE)
    await run(code, source)
    assert archived(code, source) == ["a.txt", "src/b.txt"]
    take(code, source)
    snapshot = await code.newest(source, 1)
    assert snapshot is not None

    seen.events.clear()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Spool, "draft", None)  # none is opened
        await again(code, source, snapshot, 2)
    assert seen.events == [c.blob_sha(GONE)]
    assert code.requests(source) == []

    await code.mirror(source, 1, {b"gone.txt": GONE})
    await again(code, source, snapshot, 2)
    assert archived(code, source) == ["a.txt", "gone.txt", "src/b.txt"]


@pytest.mark.parametrize("over", [False, True])
async def test_a_file_of_unknown_size_is_read_alone(
    code: CodeWorld, seen: Seen, over: bool
) -> None:
    content = b"c" * (100 if over else 3)
    source = await code.source()
    ids = await code.repository(source, 1, {**FILES, b"c.txt": content})
    await forget_size(code, ids[b"c.txt"])
    await run(code, source, max_item_bytes=50)
    held = len(archived(code, source))
    assert held == (2 if over else 3)
    take(code, source)
    snapshot = await code.newest(source, 1)
    assert snapshot is not None

    seen.events.clear()
    await again(code, source, snapshot, held, max_item_bytes=50)
    assert seen.events == [c.blob_sha(content)]
    assert code.requests(source) == []


Change = Callable[[CodeWorld, UUID], Awaitable[None]]


async def new_file(code: CodeWorld, source: UUID) -> None:
    await code.mirror(source, 1, {b"c.txt": b"gamma\n"})
    await code.add(source, 1, b"c.txt", b"gamma\n")


async def deleted_file(code: CodeWorld, source: UUID) -> None:
    await code.delete(source, 1, b"a.txt")


async def changed_file(code: CodeWorld, source: UUID) -> None:
    await code.mirror(source, 1, {b"a.txt": b"second\n"})
    await code.add(source, 1, b"a.txt", b"second\n", kind="changed")


async def new_asset(code: CodeWorld, source: UUID) -> None:
    """The same path and content under another asset."""
    await code.execute(
        "UPDATE assets SET external_id = 'old', deleted_at = now() "
        "WHERE source_id = %s AND external_id = 'repo/1/file/a.txt'",
        source,
    )
    await code.add(source, 1, b"a.txt", FILES[b"a.txt"])


async def lost_row(code: CodeWorld, source: UUID) -> None:
    """A purged asset: its manifest row goes, the snapshot and the shard still hold the file."""
    where = "WHERE source_id = %s AND external_id = 'repo/1/file/a.txt'"
    await code.execute(
        f"UPDATE assets SET current_revision_id = NULL, current_evidence_id = NULL {where}", source
    )
    await code.execute(f"DELETE FROM assets {where}", source)


CHANGES: dict[str, tuple[Change, list[str]]] = {
    "new": (new_file, ["a.txt", "c.txt", "src/b.txt"]),
    "deleted": (deleted_file, ["src/b.txt"]),
    "changed": (changed_file, ["a.txt", "src/b.txt"]),
    "new asset": (new_asset, ["a.txt", "src/b.txt"]),
    "lost manifest row": (lost_row, ["src/b.txt"]),
}


@pytest.mark.parametrize("case", CHANGES)
async def test_a_change_of_the_files_is_archived(code: CodeWorld, case: str) -> None:
    change, expected = CHANGES[case]
    source, snapshot, held = await indexed(code)
    await again(code, source, snapshot, held)
    assert code.requests(source) == []
    await change(code, source)
    await again(code, source, snapshot, held)
    assert archived(code, source) == expected


async def test_a_new_limit_for_a_file_is_noticed(code: CodeWorld) -> None:
    files = {b"a.txt": b"a" * 40, b"b.txt": b"b" * 10}
    source, snapshot, held = await indexed(code, files)
    await again(code, source, snapshot, held, max_item_bytes=20)
    assert archived(code, source) == ["b.txt"]
    take(code, source)
    lower = await code.newest(source, 1)
    assert lower is not None
    await again(code, source, lower, 1, max_item_bytes=20)
    assert code.requests(source) == []
    await again(code, source, lower, 1)
    assert archived(code, source) == ["a.txt", "b.txt"]


async def test_nothing_is_left_below_the_limit(code: CodeWorld) -> None:
    source, snapshot, held = await indexed(code)
    await again(code, source, snapshot, held, max_item_bytes=3)
    assert code.requests(source) == ["r1.delete"]
    assert await code.newest(source, 1) is None


async def test_a_file_of_the_manifest_that_is_gone_is_seen_before_any_read(
    code: CodeWorld, seen: Seen
) -> None:
    source = await code.source()
    await code.repository(source, 1, FILES)
    await code.add(source, 1, b"0gone.txt", GONE)  # sorts first
    await run(code, source)
    take(code, source)
    snapshot = await code.newest(source, 1)
    assert snapshot is not None
    await code.delete(source, 1, b"a.txt")
    seen.events.clear()
    await again(code, source, snapshot, 2)
    assert seen.events[0] == "archive"
    assert archived(code, source) == ["src/b.txt"]


def room(*sizes: int) -> int:
    """The archive bound that holds files of these sizes and names like ``a.txt``."""
    return items.ARCHIVE_OVERHEAD + sum(items.entry_bytes("a.txt", size) for size in sizes) + 10


async def test_a_new_first_file_pushes_the_last_one_out(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {b"b.txt": b"b" * 600, b"c.txt": b"c" * 600}
    monkeypatch.setattr(items, "MAX_ARCHIVE_BYTES", room(600, 600))
    source, snapshot, held = await indexed(code, files)
    await code.mirror(source, 1, {b"a.txt": b"a" * 600})
    await code.add(source, 1, b"a.txt", b"a" * 600)
    await again(code, source, snapshot, held)
    assert archived(code, source) == ["a.txt", "b.txt"]


ZOEKT: dict[str, Callable[[UUID, str], q.Tapped]] = {
    "without the repository": lambda source, s: zoekt(source),
    "another snapshot": lambda source, s: zoekt(source, {"r1": [OLD]}),
    "two snapshots": lambda source, s: zoekt(source, {"r1": [s, OLD]}),
    "too few documents": lambda source, s: zoekt(source, {"r1": [s]}, 1),
    "too many documents": lambda source, s: zoekt(source, {"r1": [s]}, 3, at=2),
}


@pytest.mark.parametrize("case", ZOEKT)
async def test_what_zoekt_does_not_serve_whole_is_archived(code: CodeWorld, case: str) -> None:
    source, snapshot, _ = await indexed(code)
    await run(code, source, ZOEKT[case](source, snapshot))
    assert code.requests(source) == [f"r1.{snapshot}.tar"]


async def test_the_files_past_the_end_are_not_read(
    code: CodeWorld, seen: Seen, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {b"a.txt": b"a" * 600, b"b.txt": b"b" * 600, b"c.txt": b"c" * 600}
    monkeypatch.setattr(items, "MAX_ARCHIVE_BYTES", room(600))
    source, snapshot, held = await indexed(code, files)
    assert held == 1
    assert seen.reads == [c.blob_sha(files[b"a.txt"])]
    seen.events.clear()
    await again(code, source, snapshot, held)
    assert seen.events == []
    assert code.requests(source) == []


async def test_a_file_past_the_end_without_a_blob_ends_the_archive(
    code: CodeWorld, seen: Seen, monkeypatch: pytest.MonkeyPatch
) -> None:
    large = b"never pushed" * 100
    monkeypatch.setattr(items, "MAX_ARCHIVE_BYTES", room(600, 1))
    source = await code.source()
    await code.repository(source, 1, {b"a.txt": b"a" * 600, b"c.txt": b"c"})
    await code.add(source, 1, b"b.txt", large)
    await run(code, source)
    assert archived(code, source) == ["a.txt"]  # c.txt would fit, and is not taken
    take(code, source)
    snapshot = await code.newest(source, 1)
    assert snapshot is not None
    seen.events.clear()
    await again(code, source, snapshot, 1)
    assert seen.events == []
    assert code.requests(source) == []


# --- a pending request -------------------------------------------------------------------------


async def pending(code: CodeWorld) -> tuple[UUID, str, str]:
    """A repository with an older snapshot and the newest one's request pending."""
    source, older, _ = await indexed(code)
    await changed_file(code, source)
    await run(code, source)
    snapshot = await code.newest(source, 1)
    assert snapshot is not None
    assert code.requests(source) == [f"r1.{snapshot}.tar"]
    return source, older, snapshot


def inode(code: CodeWorld, source: UUID, name: str) -> int:
    return (code.spool / f"brain-{source}-{name}").stat().st_ino


@pytest.mark.parametrize("serves", ["nothing", "the older snapshot"])
async def test_a_pending_archive_is_left(code: CodeWorld, seen: Seen, serves: str) -> None:
    source, older, snapshot = await pending(code)
    served = {} if serves == "nothing" else {"r1": [older]}
    first = inode(code, source, f"r1.{snapshot}.tar")
    seen.events.clear()
    await run(code, source, zoekt(source, served))
    assert seen.events == []
    assert inode(code, source, f"r1.{snapshot}.tar") == first


@pytest.mark.parametrize("case", ["changed", "second tar", "other"])
async def test_anything_beside_the_one_pending_archive_is_archived(
    code: CodeWorld, seen: Seen, case: str
) -> None:
    source, _, snapshot = await pending(code)
    name = f"r1.{snapshot}.tar"
    if case == "changed":
        await new_file(code, source)
    elif case == "second tar":
        (code.spool / f"brain-{source}-r1.{OLD}.tar").touch()
    else:
        other = f"brain-{source}-r1.{OLD}.tar"
        (code.spool / f"brain-{source}-{name}").rename(code.spool / other)
    seen.events.clear()
    await run(code, source)
    assert seen.archives == 1
    newest = await code.newest(source, 1)
    assert code.requests(source) == [f"r1.{newest}.tar"]


@pytest.mark.parametrize("beside", [True, False], ids=["second delete", "delete"])
async def test_a_pending_removal_is_not_archived_over(
    code: CodeWorld, seen: Seen, beside: bool
) -> None:
    """No blob is read for it either (M08-31 decision 4)."""
    source, _, snapshot = await pending(code)
    if not beside:
        take(code, source)
    (code.spool / f"brain-{source}-r1.delete").touch()
    seen.events.clear()
    await run(code, source)
    assert seen.events == []
    assert code.requests(source) == ["r1.delete"]
    take(code, source)
    await run(code, source)
    assert seen.archives == 1
    assert code.requests(source) == [f"r1.{snapshot}.tar"]


async def test_a_reindex_archives_whatever_is_pending(code: CodeWorld, seen: Seen) -> None:
    source, _, snapshot = await pending(code)
    first = inode(code, source, f"r1.{snapshot}.tar")
    seen.events.clear()
    env = code.env()
    client = ZoektClient(env.settings, zoekt(source, {"r1": [snapshot]}))
    try:
        await code_index_job.index_code(env, client, source, force=True)
    finally:
        await client.aclose()
    assert seen.archives == 1
    assert inode(code, source, f"r1.{snapshot}.tar") != first


async def test_a_request_the_indexer_failed_on_is_spooled_again(code: CodeWorld) -> None:
    source, _, snapshot = await pending(code)
    take(code, source)
    await run(code, source)
    assert code.requests(source) == [f"r1.{snapshot}.tar"]


# --- the two conditions of code_manifest.py ----------------------------------------------------


@pytest.mark.parametrize("status", ["failed", "denied", "skipped"])
async def test_only_a_fetched_revision_is_indexed(code: CodeWorld, status: str) -> None:
    source = await code.source()
    ids = await code.repository(source, 1, FILES)
    await code.execute(
        "UPDATE asset_revisions r SET crawl_status = %s, content_hash = NULL, reason = 'synthetic' "
        "FROM assets a "
        "WHERE r.id = a.current_revision_id AND a.id = %s",
        status,
        ids[b"a.txt"],
    )
    await run(code, source)
    assert archived(code, source) == ["src/b.txt"]
    assert await code.rows("SELECT path FROM code_index_files") == [("src/b.txt",)]


async def test_a_manifest_that_names_another_asset_is_written_again(code: CodeWorld) -> None:
    source, snapshot, held = await indexed(code)
    other = await code.source()
    strange = await code.add(other, 1, b"a.txt", FILES[b"a.txt"])
    await code.execute(
        "UPDATE code_index_files SET asset_id = a.id, revision_id = a.current_revision_id "
        "FROM assets a WHERE a.id = %s AND code_index_files.path = 'a.txt'",
        strange,
    )
    await again(code, source, snapshot, held)
    assert code.requests(source) == [f"r1.{snapshot}.tar"]
    rows = await code.rows("SELECT asset_id FROM code_index_files WHERE path = 'a.txt'")
    assert rows != [(strange,)]
