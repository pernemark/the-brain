"""An empty title in the catalog's writes (``docs/work/M12-23.md`` decisions 2, 4 and 5): ``None``
keeps the stored title, an empty text removes it, and the column never gets an empty text."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from brain.core.catalog import assets, failures, replays
from brain.core.catalog.assets import Change
from brain.core.catalog.revisions import RevisionInput
from tests.core.catalog.conftest import AConn
from tests.core.catalog.helpers import sha

pytestmark = pytest.mark.anyio
REVISION = RevisionInput("rev-1", content_hash=sha("rev-1"))


async def write(conn: AConn, source_id: UUID, title: str | None, kind: str = "changed") -> str:
    """The kind applied to ``doc``."""
    revision = None if kind == "deleted" else REVISION
    change = Change(source_id, "doc", kind, uuid4().hex, "a.md", title, revision=revision)
    done = await assets.apply_change(conn, change)
    assert done.kind is not None
    return done.kind


async def stored(conn: AConn, source_id: UUID, external_id: str = "doc") -> str | None:
    asset = await assets.get(conn, source_id, external_id)
    assert asset is not None
    return asset.title


async def put(conn: AConn, title: str | None) -> None:
    await conn.execute("UPDATE assets SET title = %s WHERE external_id = 'doc'", (title,))


async def test_a_new_asset_with_an_empty_title_has_none(aconn: AConn, source_id: UUID) -> None:
    assert await write(aconn, source_id, "") == "added"
    assert await stored(aconn, source_id) is None


@pytest.mark.parametrize(
    ("held", "given", "after"),
    [
        ("old", None, "old"),
        ("old", "", None),
        ("old", "new", "new"),
        ("", None, None),
        ("", "", None),
        ("", "new", "new"),
        (None, None, None),
        (None, "", None),
        (None, "new", "new"),
    ],
)
async def test_the_title_after_a_change(
    aconn: AConn, source_id: UUID, held: str | None, given: str | None, after: str | None
) -> None:
    await write(aconn, source_id, "first")
    await put(aconn, held)
    assert await write(aconn, source_id, given) == "changed"
    assert await stored(aconn, source_id) == after


async def test_a_deletion_and_an_ignored_change_never_remove_the_title(
    aconn: AConn, source_id: UUID
) -> None:
    await write(aconn, source_id, "old")
    assert await write(aconn, source_id, "", "deleted") == "deleted"
    assert await write(aconn, source_id, "") == "ignored"
    assert await stored(aconn, source_id) == "old"
    assert await write(aconn, source_id, "", "added") == "restored"
    assert await stored(aconn, source_id) is None


@pytest.mark.parametrize("given", ["", None])
async def test_the_failure_record_of_a_new_asset_never_stores_an_empty_text(
    aconn: AConn, source_id: UUID, given: str | None
) -> None:
    await failures.record_failed(
        aconn, source_id, "doc", "k", path="a.md", reason="InvalidInput", title=given
    )
    assert await stored(aconn, source_id) is None


@pytest.mark.parametrize(
    ("held", "given", "same"),
    [
        ("old", None, True),
        ("old", "old", True),
        ("old", "new", False),
        ("old", "", False),
        ("", "", True),
        (None, "", True),
        ("", None, True),
        (None, None, True),
        ("", "new", False),
        (None, "new", False),
    ],
)
async def test_a_replayed_change_holds_only_with_the_title_it_would_write(
    aconn: AConn, source_id: UUID, held: str | None, given: str | None, same: bool
) -> None:
    await write(aconn, source_id, "first")
    await put(aconn, held)
    replayed = Change(source_id, "doc", "changed", "k", "a.md", given, revision=REVISION)
    assert await replays.holds(aconn, replayed) is same
