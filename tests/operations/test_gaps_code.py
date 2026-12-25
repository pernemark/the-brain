"""The gap report shows the files that code search does not have (M08-31 criterion 3). Every report
is read as a user of the database role ``operator``. Real PostgreSQL, Git mirrors and spool, a
scripted Zoekt; synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from brain.operations.database_grants_policy import Role
from tests.operations.database_role_support import RoleSet, granted_database, role_set
from tests.operations.gap_support import collection, report, run
from tests.search.code_support import CodeWorld
from tests.search.test_code_index_unchanged import run as run_job
from tests.search.test_code_index_unchanged import take, zoekt

pytestmark = pytest.mark.anyio

FILES = {b"CANARY-a.txt": b"alpha\n", b"b.txt": b"beta\n", b"c.txt": b"gamma\n"}
REPO = "repo/1"


@pytest.fixture(scope="module")
def roles() -> Iterator[RoleSet]:
    with role_set() as made:
        yield made


@pytest.fixture
def db_url(roles: RoleSet) -> Iterator[str]:
    with granted_database(roles) as url:
        yield url


class Desk:
    """A catalog of code, and the report on it."""

    def __init__(self, code: CodeWorld, url: str, capsys: pytest.CaptureFixture[str]) -> None:
        self.code, self.url, self.capsys = code, url, capsys

    async def collection(self, source: UUID, external_id: str = REPO) -> UUID:
        rows = await self.code.rows(
            "INSERT INTO collections (source_id, external_id, name) VALUES (%s, %s, 'made up') "
            "RETURNING id",
            *(source, external_id),
        )
        return UUID(str(rows[0][0]))

    async def repository(self, files: dict[bytes, bytes] | None = None) -> UUID:
        """A source with one repository, which is a collection."""
        source = await self.code.source()
        held = await self.collection(source)
        await self.code.repository(source, 1, FILES if files is None else files, collection=held)
        return source

    async def missing(self, source: UUID, external_id: str | None = REPO) -> dict[str, int]:
        """The files that code search does not have, by code, as the report has them."""
        rows = await self.code.rows("SELECT name FROM sources WHERE id = %s", source)
        code, text, _ = await run(self.capsys, self.url)
        assert code == 0
        whole = await report(self.capsys, self.url)
        # The items may be named nowhere: a name can be a secret of the repository.
        assert not any(word in text + str(whole) for word in ("CANARY", "/file/"))
        found = [
            each
            for each in collection(whole[rows[0][0]], external_id)["gaps"]
            if each["kind"] == "code_not_indexed"
        ]
        assert [each["items"] for each in found] == sorted(
            (each["items"] for each in found), reverse=True
        )
        for each in found:
            line = f"gap: code_not_indexed\tcode: {each['code']}\titems: {each['items']}"
            assert line in text.splitlines()
        return {each["code"]: each["items"] for each in found}


@pytest.fixture
def desk(roles: RoleSet, db_url: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Desk:
    return Desk(CodeWorld(db_url, tmp_path), roles.url(db_url, Role.OPERATOR), capsys)


async def archived(desk: Desk, source: UUID, **values: Any) -> str:
    """The job has given the archive, and the indexer took it."""
    await run_job(desk.code, source, **values)
    take(desk.code, source)
    snapshot = await desk.code.newest(source, 1)
    assert snapshot is not None
    return snapshot


async def test_an_archive_that_is_not_served(desk: Desk) -> None:
    source = await desk.repository()
    assert await desk.missing(source) == {"no_archive": 3}
    snapshot = await archived(desk, source)
    assert await desk.missing(source) == {}  # nobody has looked again
    for _ in range(3):
        await run_job(desk.code, source)
        take(desk.code, source)
        assert await desk.missing(source) == {"not_served": 3}
    await run_job(desk.code, source, zoekt(source, {"r1": [snapshot]}, 3))
    assert await desk.missing(source) == {}


async def test_an_archive_that_waits_after_one_that_was_not_served(desk: Desk) -> None:
    source = await desk.repository()
    await archived(desk, source)
    for _ in range(2):  # the first gives the archive again, the second finds it waiting
        await run_job(desk.code, source)
        assert await desk.missing(source) == {"not_served": 3}
    noted = await desk.code.rows("SELECT unserved, waited FROM code_index_snapshots")
    assert noted == [(1, True)]


async def test_an_archive_that_waited(desk: Desk) -> None:
    source = await desk.repository()
    await run_job(desk.code, source)
    assert await desk.missing(source) == {}
    await run_job(desk.code, source)
    assert await desk.missing(source) == {"waiting": 3}
    await desk.code.mirror(source, 1, {b"b.txt": b"second\n"})
    held = await desk.code.rows("SELECT id FROM collections WHERE source_id = %s", source)
    await desk.code.add(source, 1, b"b.txt", b"second\n", kind="changed", collection=held[0][0])
    # Not served counts for the files it has; the file at its new revision is in no archive.
    assert await desk.missing(source) == {"waiting": 2, "left_out": 1}
    await run_job(desk.code, source)  # a newer archive in the place of the one that waited
    assert await desk.missing(source) == {"waiting": 3}
    take(desk.code, source)
    snapshot = await desk.code.newest(source, 1)
    await run_job(desk.code, source, zoekt(source, {"r1": [str(snapshot)]}, 3))
    assert await desk.missing(source) == {}


async def test_a_file_that_the_archive_does_not_hold(desk: Desk) -> None:
    source = await desk.repository({**FILES, b"d.txt": b"d" * 100})
    snapshot = await archived(desk, source, max_item_bytes=50)
    assert await desk.missing(source) == {"left_out": 1}
    serving = zoekt(source, {"r1": [snapshot]}, 3)
    await run_job(desk.code, source, serving, max_item_bytes=50)
    assert await desk.missing(source) == {"left_out": 1}


async def test_a_repository_in_order_has_no_line(desk: Desk) -> None:
    source = await desk.repository()
    await archived(desk, source)
    # The control: nothing else is missing either, so that --only-gaps can leave it out.
    await desk.code.execute(
        "INSERT INTO search_index_entries (asset_id, source_id, revision_id, meta_digest, "
        "terms_layout, index_name, chunks, indexed_at) SELECT id, source_id, current_revision_id, "
        "sha256(''), 'v1', 'synthetic', 1, now() FROM assets"
    )
    await desk.code.execute(
        "INSERT INTO extractions (content_hash, media_type, extractor, extractor_version, status, "
        "result_hash) VALUES (repeat('ab', 32), 'text/plain', 'made', '1', 'extracted', "
        "repeat('ab', 32))"
    )
    await desk.code.execute(
        "INSERT INTO revision_extractions (revision_id, asset_id, selection, outcome, "
        "extraction_id) SELECT a.current_revision_id, a.id, 'synthetic', 'extracted', x.id "
        "FROM assets a, extractions x"
    )
    await desk.code.execute(
        "INSERT INTO coverage_items SELECT id, source_id, collection_id, 'indexed', NULL, now() "
        "FROM assets"
    )
    (held,) = (await report(desk.capsys, desk.url)).values()
    assert collection(held, REPO)["gaps"] == []
    (held,) = (await report(desk.capsys, desk.url, "--only-gaps")).values()
    assert held["collections"] == []
    await desk.code.execute("DELETE FROM code_index_snapshots")
    (held,) = (await report(desk.capsys, desk.url, "--only-gaps")).values()
    assert collection(held, REPO)["gaps"] == [
        {"kind": "code_not_indexed", "code": "no_archive", "items": 3}
    ]


async def test_a_repository_without_an_archive(desk: Desk) -> None:
    """Every file over the limit, and no mirror. The purge: ``test_code_removal.py``."""
    source = await desk.repository()
    await run_job(desk.code, source, max_item_bytes=1)
    assert await desk.missing(source) == {"no_archive": 3}

    bare = await desk.code.source()
    held = await desk.collection(bare)
    for path, content in FILES.items():
        await desk.code.add(bare, 1, path, content, collection=held)
    await run_job(desk.code, bare)
    assert await desk.missing(bare) == {"no_archive": 3}


async def test_only_files_are_counted(desk: Desk) -> None:
    """Of the live files whose current revision was fetched, in a live collection, of a source of
    the code index's type. Mutation: an issue counts as a file."""
    source = await desk.repository({b"file.txt": b"alpha\n"})
    held = (await desk.code.rows("SELECT id FROM collections WHERE source_id = %s", source))[0][0]
    others = ("issue/1", "pull/2", f"commit/{'c' * 40}", "tree", f"file-sha256/{'d' * 64}")
    for number, other in enumerate(others):
        asset = await desk.code.add(source, 1, b"x%d" % number, b"other\n", collection=held)
        await desk.code.execute(
            "UPDATE assets SET external_id = %s WHERE id = %s", f"{REPO}/{other}", asset
        )
    assert await desk.missing(source) == {"no_archive": 1}

    await desk.code.add(source, 2, b"y.txt", b"loose\n")
    assert await desk.missing(source) == {"no_archive": 1}
    stranger = await desk.code.source()
    await desk.code.add(stranger, 2, b"z.txt", b"loose as well\n")
    assert await desk.missing(source, None) == {"no_archive": 1}

    changed = "UPDATE asset_revisions SET crawl_status = %s, content_hash = %s, reason = %s"
    before = await desk.code.rows("SELECT id, content_hash FROM asset_revisions")
    await desk.code.execute(changed, "failed", None, "FetchBroke")
    assert await desk.missing(source) == {}
    for revision, content in before:
        await desk.code.execute(f"{changed} WHERE id = %s", "fetched", content, None, revision)
    assert await desk.missing(source) == {"no_archive": 1}

    await desk.code.execute("UPDATE sources SET connector_type = 'web' WHERE id = %s", source)
    assert await desk.missing(source) == {}
    await desk.code.execute("UPDATE sources SET connector_type = 'github' WHERE id = %s", source)
    await desk.code.execute("UPDATE collections SET retired_at = now() WHERE id = %s", held)
    assert await desk.missing(source) == {}
    await desk.code.execute("UPDATE collections SET retired_at = NULL WHERE id = %s", held)
    assert await desk.missing(source) == {"no_archive": 1}
    await desk.code.delete(source, 1, b"file.txt")
    assert await desk.missing(source) == {}


async def test_two_repositories_of_one_collection(desk: Desk) -> None:
    """Each file by the newest manifest of its own repository, and by no other source's."""
    source = await desk.repository()
    held = (await desk.code.rows("SELECT id FROM collections WHERE source_id = %s", source))[0][0]
    await desk.code.repository(source, 2, {b"b.txt": b"beta\n"}, collection=held)
    await run_job(desk.code, source)
    snapshot = await desk.code.newest(source, 1)
    take(desk.code, source)
    await run_job(desk.code, source, zoekt(source, {"r1": [str(snapshot)]}, 3))
    assert await desk.missing(source) == {"not_served": 1}

    other = await desk.repository()
    assert await desk.missing(other) == {"no_archive": 3}
    assert await desk.missing(source) == {"not_served": 1}
