"""The ``code_index`` job on a spool the test reads itself, with a scripted Zoekt (M08-5 criteria
3 and 10). Real PostgreSQL and Git mirrors; synthetic data only."""

from __future__ import annotations

import io
import os
import tarfile
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest

from brain.core.connector_errors import MirrorFailed
from brain.core.git_mirror import Mirror
from brain.search import code_index_job
from brain.search import code_items_policy as items
from brain.search import code_manifest as manifest
from brain.search.code_archive import write_archive
from brain.search.code_items_policy import CodeFile
from brain.search.code_spool import Draft
from brain.search.search_errors import CodeIndexUnavailable, SpoolFailed
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.code_support import CodeWorld

pytestmark = pytest.mark.anyio

FILES = {b"a.txt": b"alpha\n", b"src/b.txt": b"beta\n"}


def snapshot(files: dict[bytes, bytes]) -> str:
    """The snapshot id, computed from its definition."""
    ids = UUID(int=0), UUID(int=0)
    return items.snapshot_id(
        items.in_order(
            CodeFile(items.escape(path), "", c.blob_sha(content), *ids, None)
            for path, content in files.items()
        )
    )


A = snapshot(FILES)
TAR = f"r1.{A}.tar"


def serving(source: UUID, **repositories: str) -> dict[str, str]:
    return {f"brain-{source}-{key}": version for key, version in repositories.items()}


async def run(code: CodeWorld, source: UUID, **repositories: str) -> None:
    await code.run(source, c.scripted(listed=serving(source, **repositories)))


async def snapshots(code: CodeWorld, source: UUID) -> list[str]:
    rows = await code.rows(
        "SELECT snapshot FROM code_index_snapshots WHERE source_id = %s ORDER BY created_at", source
    )
    return [str(row[0]) for row in rows]


async def test_the_archive_and_its_manifest(code: CodeWorld) -> None:
    source = await code.source()
    ids = await code.repository(source, 1, FILES)
    await run(code, source)
    assert code.requests(source) == [TAR]
    assert os.listdir(code.spool) == [f"brain-{source}-{TAR}"]
    with tarfile.open(code.spool / f"brain-{source}-{TAR}") as archive:
        assert archive.getnames() == ["a.txt", "src/b.txt"]
    rows = await code.rows(
        "SELECT f.repo_key, f.snapshot, f.path, f.asset_id, r.source_revision "
        "FROM code_index_files f JOIN asset_revisions r ON r.id = f.revision_id ORDER BY f.path"
    )
    assert rows == [
        ("r1", A, path.decode(), ids[path], f"git:{c.blob_sha(content)}")
        for path, content in FILES.items()
    ]
    assert code.connect.peak <= 2


async def test_an_unchanged_repository_reads_no_blob_and_spools_nothing(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await code.source()
    await code.repository(source, 1, FILES)
    await run(code, source)
    (code.spool / f"brain-{source}-{TAR}").unlink()

    async def refuse(*args: Any, **values: Any) -> bytes:
        raise AssertionError("a blob was read")

    with monkeypatch.context() as patch:
        patch.setattr(Mirror, "blob", refuse)
        await run(code, source, r1=A)
    assert code.requests(source) == []
    # Whatever else Zoekt serves is replaced: nothing, an older shard, or two shards at once. Each
    # time for the first job that sees it; the second one in a row waits (M08-31 decision 2).
    for served in ({}, {"r1": "0" * 64}):
        await run(code, source, r1=A)
        await run(code, source, **served)
        assert code.requests(source) == [TAR]
        (code.spool / f"brain-{source}-{TAR}").unlink()


async def test_a_file_the_mirror_lacks_does_not_spool_each_time(code: CodeWorld) -> None:
    source = await code.source()
    await code.repository(source, 1, FILES)
    await code.add(source, 1, b"gone.txt", b"never pushed\n")
    await run(code, source)
    assert code.requests(source) == [TAR]
    (code.spool / f"brain-{source}-{TAR}").unlink()
    await run(code, source, r1=A)
    assert os.listdir(code.spool) == []


async def test_what_is_not_indexed(code: CodeWorld) -> None:
    source = await code.source()
    await code.repository(source, 1, FILES)
    large = b"l" * (items.MAX_INDEXED_FILE_BYTES + 1)
    more = {b"large.bin": large, b"\xff.txt": b"not UTF-8\n", b"deleted.txt": b"deleted\n"}
    await code.repository(source, 1, more)
    await code.delete(source, 1, b"deleted.txt")
    await code.execute(
        "UPDATE assets SET current_revision_id = NULL WHERE external_id = 'repo/1/file/a.txt'"
    )
    await run(code, source)
    assert code.requests(source) == [f"r1.{snapshot({b'src/b.txt': b'beta' + bytes([10])})}.tar"]


async def test_a_changed_file_changes_the_snapshot_and_two_are_kept(code: CodeWorld) -> None:
    source = await code.source()
    await code.repository(source, 1, FILES)
    await run(code, source)
    made = [A]
    for content in (b"second\n", b"third\n"):
        await code.mirror(source, 1, {b"a.txt": content})
        await code.add(source, 1, b"a.txt", content, kind="changed")
        await run(code, source, r1=made[-1])
        made.append(snapshot({**FILES, b"a.txt": content}))
        assert code.requests(source) == [f"r1.{made[-1]}.tar"]
        assert await snapshots(code, source) == made[-2:]


async def test_a_reused_snapshot_is_the_newest_again(code: CodeWorld) -> None:
    source = await code.source()
    await code.repository(source, 1, FILES)
    await run(code, source)
    content = b"second\n"
    second = snapshot({**FILES, b"a.txt": content})
    await code.mirror(source, 1, {b"a.txt": content})
    await code.add(source, 1, b"a.txt", content, kind="changed")
    await run(code, source, r1=A)
    await code.add(source, 1, b"a.txt", FILES[b"a.txt"], kind="changed")
    await run(code, source, r1=second)
    assert await snapshots(code, source) == [second, A]
    assert code.requests(source) == [TAR]
    third = b"third\n"
    await code.mirror(source, 1, {b"a.txt": third})
    await code.add(source, 1, b"a.txt", third, kind="changed")
    await run(code, source, r1=A)
    assert await snapshots(code, source) == [A, snapshot({**FILES, b"a.txt": third})]


async def test_last_file_deleted_sends_removal(code: CodeWorld) -> None:
    source = await code.source()
    await code.repository(source, 1, FILES)
    await run(code, source)
    for path in FILES:
        await code.delete(source, 1, path)
    await run(code, source, r1=A)
    assert code.requests(source) == ["r1.delete"]
    request = code.spool / f"brain-{source}-r1.delete"
    assert (request.stat().st_size, request.stat().st_mode & 0o777) == (0, 0o640)
    assert await snapshots(code, source) == []
    request.unlink()
    await run(code, source)
    assert os.listdir(code.spool) == []


async def test_a_shard_from_before_the_branch_named_the_snapshot_is_replaced(
    code: CodeWorld,
) -> None:
    """Zoekt holds the current snapshot, on the branch ``brain`` of the earlier indexer."""
    source = await code.source()
    await code.repository(source, 1, FILES)
    await run(code, source)
    (code.spool / f"brain-{source}-{TAR}").unlink()
    listed = c.listing(serving(source, r1=A))
    listed["List"]["Repos"][0]["Repository"]["Branches"][0]["Name"] = "brain"
    zoekt = q.Tapped(lambda _: httpx.Response(200, json=listed))
    await code.run(source, zoekt)
    assert code.requests(source) == [TAR]
    (code.spool / f"brain-{source}-{TAR}").unlink()
    for path in FILES:
        await code.delete(source, 1, path)
    await code.run(source, zoekt)
    assert code.requests(source) == ["r1.delete"]


@pytest.mark.parametrize("how", ["deleted", "large", "missing", "no mirror"])
async def test_empty_set_clears_pending_request_without_shard(code: CodeWorld, how: str) -> None:
    source = await code.source()
    await code.repository(source, 1, {b"a.txt": b"alpha\n"})
    await run(code, source)
    assert len(code.requests(source)) == 1
    values: dict[str, Any] = {}
    if how == "deleted":
        await code.delete(source, 1, b"a.txt")
    elif how == "large":
        values = {"max_item_bytes": 3}
    elif how == "missing":
        await code.add(source, 1, b"a.txt", b"never pushed\n", kind="changed")
    else:
        empty = code.tmp / "empty"
        empty.mkdir(mode=0o700)
        values = {"git_mirror_dir": str(empty)}
    await code.run(source, c.scripted(), **values)
    # The indexer may be at work on the archive, so its shard is asked to go (M12-78).
    assert code.requests(source) == ["r1.delete"]
    assert await snapshots(code, source) == []
    await code.run(source, c.scripted(), **values)  # left until the indexer takes it (M08-31)
    assert code.requests(source) == ["r1.delete"]
    (code.spool / f"brain-{source}-r1.delete").unlink()
    await code.run(source, c.scripted(), **values)
    assert os.listdir(code.spool) == []


async def test_a_pending_removal_gives_way_to_no_archive(code: CodeWorld) -> None:
    """The first job after the indexer has taken it archives the repository (M08-31)."""
    source = await code.source()
    await code.repository(source, 1, FILES)
    for name in (f"r1.{'0' * 64}.tar", "r1.delete"):
        (code.spool / f"brain-{source}-{name}").touch()
    await run(code, source)
    assert code.requests(source) == ["r1.delete"]
    (code.spool / f"brain-{source}-r1.delete").unlink()
    await run(code, source)
    assert code.requests(source) == [TAR]


async def test_the_manifest_is_written_before_the_archive_is_spooled(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await code.source()
    await code.repository(source, 1, FILES)
    order: list[str] = []
    write, publish = manifest.write, Draft.publish

    async def spy_write(*args: Any) -> None:
        order.append("manifest")
        await write(*args)

    def spy_publish(draft: Draft, suffix: str) -> None:
        order.append("spool")
        publish(draft, suffix)

    monkeypatch.setattr(manifest, "write", spy_write)
    monkeypatch.setattr(Draft, "publish", spy_publish)
    await run(code, source)
    assert order == ["manifest", "spool"]


async def test_a_failed_manifest_spools_nothing(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await code.source()
    await code.repository(source, 1, FILES)

    async def fail(*args: Any) -> None:
        raise psycopg.OperationalError

    monkeypatch.setattr(manifest, "write", fail)
    with pytest.raises(psycopg.OperationalError):
        await run(code, source)
    assert os.listdir(code.spool) == []


@pytest.mark.parametrize("files", [FILES, {}])
async def test_spool_holds_source_key_share(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch, files: dict[bytes, bytes]
) -> None:
    source = await code.source()
    await code.repository(source, 1, FILES)
    if not files:
        for path in FILES:
            await code.delete(source, 1, path)
    waited: list[bool] = []
    publish = Draft.publish

    def spy(draft: Draft, suffix: str) -> None:
        with psycopg.connect(code.connect.url) as other:
            other.execute("SET lock_timeout = '200ms'")
            try:
                other.execute("SELECT 1 FROM sources WHERE id = %s FOR UPDATE", (source,))
                waited.append(False)
            except psycopg.errors.LockNotAvailable:
                waited.append(True)
        publish(draft, suffix)

    monkeypatch.setattr(Draft, "publish", spy)
    await run(code, source, r1="0" * 64)
    assert waited == [True]


async def test_without_the_settings_nothing_happens(code: CodeWorld) -> None:
    source = await code.source()
    await code.repository(source, 1, FILES)
    tapped = c.scripted()
    before = code.connect.peak
    code.connect.peak = 0
    await code.run(source, tapped, zoekt_url=None)
    await code.run(source, tapped, zoekt_spool_dir=None)
    assert code.connect.peak == 0 < before
    assert tapped.exchanges == []
    assert os.listdir(code.spool) == []


async def test_a_disabled_or_other_source_does_nothing(code: CodeWorld) -> None:
    off = await code.source(enabled=False)
    web = await code.source("web")
    for source in (off, web):
        await code.repository(source, 1, FILES)
        tapped = c.scripted()
        await code.run(source, tapped)
        assert tapped.exchanges == []
    assert os.listdir(code.spool) == []
    assert await code.rows("SELECT 1 FROM code_index_snapshots") == []


async def test_a_source_disabled_during_the_job_is_not_spooled(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await code.source()
    await code.repository(source, 1, FILES)
    write = write_archive

    async def disable(*args: Any) -> Any:
        await code.execute("UPDATE sources SET enabled = false WHERE id = %s", source)
        return await write(*args)

    monkeypatch.setattr(code_index_job, "write_archive", disable)
    await run(code, source)
    assert os.listdir(code.spool) == []
    assert await snapshots(code, source) == []


async def test_failures_have_fixed_text(code: CodeWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    source = await code.source()
    await code.repository(source, 1, FILES)
    down = c.failing(lambda _: httpx.Response(503, content=b"SECRET-TEXT"))
    with pytest.raises(CodeIndexUnavailable) as unavailable:
        await code.run(source, down)
    assert str(unavailable.value) == CodeIndexUnavailable.text
    missing = str(code.tmp / "SECRET-TEXT")
    with pytest.raises(SpoolFailed) as spool:
        await code.run(source, c.scripted(), zoekt_spool_dir=missing)
    assert str(spool.value) == SpoolFailed.text

    async def broken(*args: Any, **values: Any) -> bytes:
        raise MirrorFailed("integrity")

    monkeypatch.setattr(Mirror, "blob", broken)
    with pytest.raises(MirrorFailed):
        await run(code, source)
    assert os.listdir(code.spool) == []


async def test_a_full_spool_fails_the_job_and_leaves_no_draft(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await code.source()
    await code.repository(source, 1, FILES)

    def full(*args: Any) -> None:
        raise OSError(28, "SECRET-TEXT")

    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(SpoolFailed):
        await run(code, source)
    assert os.listdir(code.spool) == []
    assert await snapshots(code, source) == []


async def test_the_manifest_goes_with_its_source_and_revisions(code: CodeWorld) -> None:
    source = await code.source()
    ids = await code.repository(source, 1, FILES)
    await run(code, source)
    await code.execute(
        "UPDATE assets SET current_revision_id = NULL, current_evidence_id = NULL "
        "WHERE source_id = %s",
        source,
    )
    count = "SELECT count(*) FROM code_index_files"
    await code.execute("DELETE FROM assets WHERE id = %s", ids[b"a.txt"])
    assert await code.rows(count) == [(1,)]
    await code.execute("DELETE FROM assets WHERE source_id = %s", source)
    assert await code.rows("SELECT count(*) FROM code_index_snapshots") == [(1,)]
    await code.execute("DELETE FROM sources WHERE id = %s", source)
    assert await code.rows("SELECT count(*) FROM code_index_snapshots") == [(0,)]


async def test_two_repositories_have_their_own_archives(code: CodeWorld) -> None:
    source = await code.source()
    await code.repository(source, 1, FILES)
    await code.repository(source, 12, {b"a.txt": b"twelve\n"}, full="acme/other")
    await run(code, source)
    other = snapshot({b"a.txt": b"twelve\n"})
    assert code.requests(source) == [TAR, f"r12.{other}.tar"]
    data = io.BytesIO((code.spool / f"brain-{source}-r12.{other}.tar").read_bytes())
    with tarfile.open(fileobj=data) as archive:
        assert archive.getnames() == ["a.txt"]
