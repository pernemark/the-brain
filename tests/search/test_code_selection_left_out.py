"""A repository whose shard may hold a file that nothing names is left out, however it came to that
(M08-28 criterion 4): a path without an archive name, one changed by hand to a segment of plain dots
among them, or a lost row. Real PostgreSQL; synthetic data only."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest

from brain.search import code_search
from tests.permissions.set_support import add
from tests.search import query_support as q
from tests.search.code_support import CodeWorld
from tests.search.selection_support import NEW, OLD, item, keep, paths

pytestmark = pytest.mark.anyio

# Read in full at once, and by its first file first.
SIZES = (3, code_search.SMALL + 1)
# What the path of a file is changed to; ``None`` deletes its row.
CASES = {
    "a lost row": None,
    "an escaped segment of two dots": "%2E%2E/a",
    "a broken escape": "%zz",
    "not UTF-8": "%FF",
    "an escape that is none": "%41",
    "three dots": "...",
    "a segment of two dots": "a/..",
    "a segment of one dot": "./a",
    "a segment of many dots": "a/...../b",
    "a slash at the end": "a/",
    "a line end": "a\n",
    "a character that no escaped path has": "日.txt",
}


async def readable(code: CodeWorld, source: UUID) -> set[tuple[str, str]]:
    subject = q.alice()
    async with code.connect() as conn:
        caller = code_search._Caller(
            conn, subject, q.scope(subject, source), q.DAY, None, lambda: datetime.now(UTC)
        )
        found = await code_search._readable(caller, frozenset({str(source)}))
    return {(key.repo_key, key.snapshot) for _, key in found}


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("case", CASES)
async def test_a_snapshot_with_a_file_that_nothing_names(
    code: CodeWorld, case: str, size: int
) -> None:
    """Alone in its repository, and as the older of two snapshots, of which the newer stays. The
    repository beside them has the names that the first two are given."""
    source = await code.source()
    files = {path: item(source) for path in [*paths(size), "...a", "a/..b", "%2E%2E%2E"]}
    held = {path: one.id for path, one in files.items()}
    async with code.connect() as conn:
        await add(conn, list(files.values()))
        both = {(repo, snapshot): held for repo in (2, 3) for snapshot in (OLD, NEW)}
        await keep(conn, source, {(1, NEW): held} | both)
    whole = {("r2", NEW), ("r3", OLD), ("r3", NEW)}
    assert await readable(code, source) == whole | {("r1", NEW), ("r2", OLD)}

    path = CASES[case]
    which = (
        "source_id = %s AND path = %s AND (repo_key = 'r1' OR repo_key = 'r2' AND snapshot = %s)"
    )
    changed = (
        "DELETE FROM code_index_files"
        if path is None
        else ("UPDATE code_index_files SET path = %s")
    )
    last = max(paths(size))
    given = (source, last, OLD) if path is None else (path, source, last, OLD)
    await code.execute(f"{changed} WHERE {which}", *given)
    assert await readable(code, source) == whole
