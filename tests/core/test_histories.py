"""An older revision gives its commit only under the history its collection has now
(``docs/work/M12-106.md`` criteria 10 and 11).

Real PostgreSQL through the real handlers, the answer read over HTTP and MCP. The mutation a test
turns red on is in its docstring. Synthetic data only.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import pytest

from tests.core.engine_support import Rig, make_rig
from tests.core.history_support import (
    cited,
    edit,
    hold,
    name,
    pinned,
    revision,
    stored,
)
from tests.core.listed_link_support import lists_links
from tests.mcp.older_support import AFTER, BEFORE, Readers, extract, readers

pytestmark = pytest.mark.anyio


@pytest.fixture
async def rig(engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url) as made:
        lists_links(made)
        yield made


async def two_revisions(rig: Rig, history: str | None, ext: str = "a") -> str:
    """``ext`` captured at ``c1`` and then at ``c2``, both under ``history``; the older revision."""
    hold(rig, ext, history, "c1")
    await rig.sync()
    await extract(rig)
    older = await revision(rig, ext, "c1")
    edit(rig, ext, "c2")
    await rig.sync()
    return older


def both(rig: Rig) -> list[str]:
    return [rig.principal("g")]


async def link_of(seen: Readers, older: str | None = None, ext: str = "a") -> str:
    found = await cited(seen, ext, older)
    for who in (AFTER,):  # who joined the named team afterwards is told the same
        assert await cited(seen, ext, older, who) == found
    return str(found["link"])


# --- criterion 10: an older revision after a new history ------------------------------------------


async def test_an_older_revision_keeps_its_commit_until_the_history_is_new(rig: Rig) -> None:
    """Red on: the comparison is left out; the batch's name is not stored."""
    older = await two_revisions(rig, "h1")
    async with readers(rig, both(rig), both(rig)) as seen:
        before = await cited(seen, "a", older)
        assert before["link"] == pinned("c1", "a")
        text = json.loads(await seen.body(BEFORE, "a", older))["results"][0]["content"]
        name(rig, "h2")
        await rig.sync()  # a batch that names the new history, with no change of the item
        after = await cited(seen, "a", older)
        assert await cited(seen, "a", older, AFTER) == after
        assert after["link"] == pinned("c2", "a")  # the asset's link of now
        assert (after["revision"], after["captured_at"]) == (
            before["revision"],
            before["captured_at"],
        )
        answer = json.loads(await seen.body(BEFORE, "a", older))
        assert answer["results"][0]["content"] == text
        assert "stale" in answer["results"][0]["warnings"]
    assert await stored(rig) == ("h2", "h1")


async def test_a_revision_of_the_new_history_gives_its_commit_when_older(rig: Rig) -> None:
    hold(rig, "a", "h1", "c1")
    await rig.sync()
    name(rig, "h2")
    edit(rig, "a", "c2")
    await rig.sync()
    await extract(rig)
    middle = await revision(rig, "a", "c2")
    edit(rig, "a", "c3")
    await rig.sync()
    async with readers(rig, both(rig), both(rig)) as seen:
        assert await link_of(seen, middle) == pinned("c2", "a")
        assert await link_of(seen) == pinned("c3", "a")  # the current one looks at no history


# --- criterion 11: unknown is closed --------------------------------------------------------------


@pytest.mark.parametrize("of_revision", [None, "same", "other"])
@pytest.mark.parametrize("of_collection", [None, "same", "other"])
async def test_the_table_of_the_two_columns(
    rig: Rig, of_revision: str | None, of_collection: str | None
) -> None:
    """Red on: ``=`` for ``IS NOT DISTINCT FROM`` (null and null); null against a name counts as
    the same. ``same`` is the name "h"; ``other`` another one."""
    older = await two_revisions(rig, "h")
    names = {None: None, "same": "h", "other": "i"}
    await rig.rows(
        "UPDATE asset_revisions SET link_history = %s WHERE source_revision = %s",
        names[of_revision],
        older,
    )
    await rig.rows(
        "UPDATE collections SET history = %s WHERE source_id = %s",
        names[of_collection],
        rig.source_id,
    )
    gives = names[of_revision] == names[of_collection]
    async with readers(rig, both(rig), both(rig)) as seen:
        assert await link_of(seen, older) == pinned("c1" if gives else "c2", "a")
        assert await link_of(seen) == pinned("c2", "a")


async def test_a_row_from_before_is_closed_and_the_name_stays(rig: Rig) -> None:
    """A link stored without a name, in a collection named once: a batch and a listing that name
    nothing later take nothing away. Red on: a listing or a batch without a name stores null."""
    older = await two_revisions(rig, None)
    name(rig, "h")
    await rig.sync()
    name(rig, None)
    await rig.sync()
    await rig.reconcile()
    assert await stored(rig) == ("h", "h")
    async with readers(rig, both(rig), both(rig)) as seen:
        assert await link_of(seen, older) == pinned("c2", "a")
    name(rig, "h")


async def test_without_any_history_nothing_is_closed(rig: Rig) -> None:
    older = await two_revisions(rig, None)
    await rig.reconcile()
    async with readers(rig, both(rig), both(rig)) as seen:
        assert await link_of(seen, older) == pinned("c1", "a")


@pytest.mark.parametrize("by", ["reconcile", "sync"])
async def test_the_same_link_under_a_new_name_takes_the_name(rig: Rig, by: str) -> None:
    """After the upgrade or a lost mirror. Red on: the link alone is compared before the write, in
    ``record`` and in the reconcile."""
    hold(rig, "a", None if by == "sync" else "h1", "c1")
    await rig.sync()
    await extract(rig)
    older = await revision(rig, "a", "c1")
    name(rig, "h2")
    if by == "sync":  # the content is recorded again: the same revision, the same link
        rig.backend.change("a", b"a at c1")
        await rig.sync()
    else:  # listed with the same link; no sync has named h2
        await rig.reconcile()
    ((kept,),) = await rig.rows("SELECT link_history FROM asset_revisions")
    assert kept == "h2"
    edit(rig, "a", "c2")
    await rig.sync()
    async with readers(rig, both(rig), both(rig)) as seen:
        assert await link_of(seen, older) == pinned("c1", "a")


@pytest.mark.parametrize("new", ["h2", None])
async def test_an_item_moved_to_another_collection_is_closed(rig: Rig, new: str | None) -> None:
    older = await two_revisions(rig, "h1")
    rig.backend.collection("B", "Collection B")
    name(rig, new, "B")
    rig.backend.items["a"].collection = "B"
    edit(rig, "a", "c3")
    await rig.sync()
    async with readers(rig, both(rig), both(rig)) as seen:
        assert await link_of(seen, older) == pinned("c3", "a")
