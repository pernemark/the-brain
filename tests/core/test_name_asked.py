"""A new reader of an item without text does not see its earlier name (``docs/work/M12-118.md``
criteria 1, 2, 4 and 5), over the real ``sync`` and ``reconcile`` handlers and real PostgreSQL.

SYNTHETIC FIXTURES. Visibility is asked of ``brain.permissions``, which ``search``, ``related``,
``read`` and the listing of a source use. ``g`` has the item throughout.
"""

from __future__ import annotations

import contextlib
import dataclasses
from collections.abc import AsyncIterator

import psycopg
import pytest

from brain.core.connector_api import ConnectorError, RateLimited
from tests.core.confirm_support import Calling
from tests.core.engine_support import Rig, make_rig
from tests.core.name_support import (
    NEW_LINK,
    NEW_PATH,
    NEW_TITLE,
    OLD_LINK,
    OLD_PATH,
    OLD_TITLE,
    SHAPES,
    Large,
    LargeCalling,
    LargeCallless,
    named,
    open_item,
    shown_name,
    textless,
)
from tests.core.test_one_moment import HANDLERS, event, on_call, run

pytestmark = pytest.mark.anyio
OLD = {"path": OLD_PATH, "title": OLD_TITLE, "link": OLD_LINK}
NEW = {"path": NEW_PATH, "title": NEW_TITLE, "link": NEW_LINK}


@pytest.fixture(params=SHAPES, ids=lambda shape: shape.__name__.lower())
async def rig(request: pytest.FixtureRequest, engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url, connector_cls=request.param) as made:
        made.backend.lists_links = True
        yield made


def rename(rig: Rig, what: str) -> None:
    """The source gives the item another path, title or link, alone."""
    connector = rig.connector
    assert isinstance(connector, Large)
    has_call = not isinstance(connector, LargeCallless)
    if what == "path":
        rig.backend.rename("x", NEW_PATH)
    elif what == "title" and has_call:  # with the revision, as the contract of the call has it
        rig.backend.retitle("x", NEW_TITLE)
    elif what == "title":
        connector.titles["x"] = NEW_TITLE
    else:
        rig.backend.links["x"] = NEW_LINK
        if has_call:
            rig.backend.change("x", b"two")


async def prepare(rig: Rig, state: str, why: str) -> None:
    """``x`` with its old name, for ``g``, without text from the next run on."""
    rig.add("other", b"other", "g")
    if state in ("at rest", "restored"):
        named(rig, "x", "g")
        textless(rig, "x", why)
    elif state == "had text":
        named(rig, "x", "g")
    await rig.sync()
    await rig.reconcile()
    if state == "new":
        named(rig, "x", "g")
        textless(rig, "x", why)
    elif state == "had text":
        rig.backend.change("x", b"a new text")
        textless(rig, "x", why)
    elif state == "restored":
        rig.backend.delete("x")
        await rig.sync()
        named(rig, "x", "g")
    else:
        event(rig, "x")


async def race(rig: Rig, handler: str, what: str) -> None:
    """``x`` is renamed and then opened to ``h``, between the listing and the read."""

    def act() -> None:
        rename(rig, what)
        open_item(rig, "x", "g", "h")

    on_call(rig, "permissions", "x", 1, act)
    await run(rig, handler)
    rig.connector.hooks.clear()


async def no_earlier_name(rig: Rig, what: str) -> None:
    if await rig.sees("x", "h"):
        assert OLD[what] not in await shown_name(rig, "x")


async def the_new_one_later(rig: Rig, what: str, seen: bool = True) -> None:
    connector = rig.connector
    assert isinstance(connector, Large)
    if what == "title" and "x" in connector.titles:
        rig.backend.retitle("x", NEW_TITLE)  # the event that brings it
    elif what == "link" and isinstance(connector, LargeCallless):
        rig.backend.change("x", b"two")
    await rig.sync()
    await rig.reconcile()
    assert await rig.sees("x", "h") is seen
    if seen:
        assert OLD[what] not in await shown_name(rig, "x")


@pytest.mark.parametrize("at_one_moment", [False, True])
@pytest.mark.parametrize("what", ["path", "title", "link"])
@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_new_reader_does_not_see_the_earlier_name(
    rig: Rig, handler: str, what: str, at_one_moment: bool
) -> None:
    rig.backend.at_one_moment = at_one_moment
    await prepare(rig, "at rest", "large")
    await race(rig, handler, what)
    await no_earlier_name(rig, what)
    await the_new_one_later(rig, what)


@pytest.mark.parametrize("why", ["large", "failed", "skipped"])
@pytest.mark.parametrize("state", ["at rest", "new", "restored", "had text"])
@pytest.mark.parametrize("handler", HANDLERS)
async def test_however_the_item_came_to_have_no_text(
    engine_url: str, handler: str, state: str, why: str
) -> None:
    """Criterion 2. Only a listing says ``skipped``."""
    if why == "skipped" and handler == "sync":
        pytest.skip("a change is not listed as skipped")
    for shape in (LargeCalling, LargeCallless):
        async with make_rig(engine_url, connector_cls=shape) as made:
            made.backend.lists_links = True
            await prepare(made, state, why)
            await race(made, handler, "path")
            await no_earlier_name(made, "path")
            # without the call, a fetch that fails names nothing
            seen = shape is LargeCalling or why != "failed"
            await the_new_one_later(made, "path", seen)


@pytest.mark.parametrize("at_one_moment", [False, True])
@pytest.mark.parametrize("handler", HANDLERS)
async def test_an_item_that_was_not_renamed_is_seen_after_the_same_run(
    rig: Rig, handler: str, at_one_moment: bool
) -> None:
    """Criterion 4."""
    rig.backend.at_one_moment = at_one_moment
    await prepare(rig, "at rest", "large")
    open_item(rig, "x", "g", "h")
    await run(rig, handler)
    assert await rig.sees("x", "g")
    assert await rig.sees("x", "h")


@pytest.mark.parametrize("at_one_moment", [False, True])
async def test_another_title_at_the_stored_revision_is_a_no(
    engine_url: str, monkeypatch: pytest.MonkeyPatch, at_one_moment: bool
) -> None:
    """The guard of decision 3: the call says yes against its contract."""
    async with make_rig(engine_url, connector_cls=LargeCalling) as rig:
        rig.backend.at_one_moment = at_one_moment
        await prepare(rig, "at rest", "large")
        open_item(rig, "x", "g", "h")
        given = rig.connector.change_of
        retitled = lambda e: dataclasses.replace(given(e), title=NEW_TITLE)  # noqa: E731
        monkeypatch.setattr(rig.connector, "change_of", retitled)
        await rig.sync()
        assert not await rig.sees("x", "g")
        assert not await rig.sees("x", "h")
        await rig.reconcile()
        assert await rig.sees("x", "g")
        assert await rig.sees("x", "h")


# --- criterion 5: after a no ------------------------------------------------------------------

ROWS = [  # held before, read, changes what is shown, who of g, h and k sees after
    ("gk", "gh", True, ""),
    ("gk", "gh", False, "g"),
    ("*", "g", True, ""),
    ("*", "g", False, "g"),  # nobody new: nothing is asked, the read as it is
    ("g", "*", True, ""),
    ("g", "*", False, "g"),
    ("gk", "g", True, ""),
    ("gk", "g", False, "g"),  # the withdrawal
]


def refuse(rig: Rig) -> None:
    """Every question about ``x`` from here on is answered no."""
    connector = rig.connector
    if isinstance(connector, LargeCallless):
        connector.fail_fetch["x"] = ConnectorError("synthetic")
    else:
        assert isinstance(connector, Calling)
        connector.refuse = True


@pytest.mark.parametrize(("before", "read", "changes", "after"), ROWS)
@pytest.mark.parametrize("handler", HANDLERS)
async def test_after_a_no(
    rig: Rig, handler: str, before: str, read: str, changes: bool, after: str
) -> None:
    await prepare(rig, "at rest", "large")
    open_item(rig, "x", *before)
    await rig.reconcile()
    refuse(rig)
    open_item(rig, "x", *read)
    if changes:
        rig.backend.rename("x", NEW_PATH)
    elif handler == "sync":
        event(rig, "x")
    await run(rig, handler)
    for name in "ghk":
        assert await rig.sees("x", name) is (name in after), name


@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_limit_at_the_question_adds_nobody(rig: Rig, handler: str) -> None:
    await prepare(rig, "at rest", "large")
    open_item(rig, "x", "g", "h")
    connector = rig.connector
    if isinstance(connector, LargeCallless):
        on_call(rig, "permissions", "x", 2, lambda: connector.fail_fetch.update(x=RateLimited(1)))
    else:
        assert isinstance(connector, Calling)
        connector.fail_gives = RateLimited(1)
    with contextlib.suppress(RateLimited):
        await run(rig, handler)
    assert await rig.sees("x", "g")
    assert not await rig.sees("x", "h")
    connector.hooks.clear()
    connector.fail_fetch.clear()
    if isinstance(connector, Calling):
        connector.fail_gives = None
    await run(rig, handler)
    assert await rig.sees("x", "h")


@pytest.mark.parametrize("at_one_moment", [False, True])
async def test_a_name_written_between_the_question_and_the_lock(
    engine_url: str, at_one_moment: bool
) -> None:
    """The answer is judged under the asset's lock (decision 7)."""
    async with make_rig(engine_url, connector_cls=LargeCalling) as rig:
        rig.backend.at_one_moment = at_one_moment
        await prepare(rig, "at rest", "large")
        open_item(rig, "x", "g", "h")

        async def another_writes() -> None:
            async with await psycopg.AsyncConnection.connect(rig.url) as conn:
                await conn.execute("UPDATE assets SET title = 'Other' WHERE external_id = 'x'")

        rig.connector.hooks["gives"] = another_writes
        await rig.reconcile()
        assert not await rig.sees("x", "h")


# --- criterion 6: requests, counted -----------------------------------------------------------


@pytest.mark.parametrize("shape", [LargeCalling, LargeCallless])
async def test_what_is_asked_is_counted(engine_url: str, shape: type[LargeCalling]) -> None:
    async with make_rig(engine_url, connector_cls=shape) as rig:
        names = [f"x{number:04}" for number in range(1000)]
        for ext in names:
            rig.add(ext, b"one", "g")
            rig.backend.skipped[ext] = "synthetic"
        await rig.reconcile()
        connector = rig.connector
        connector.fetched.clear()
        if isinstance(connector, Calling):
            connector.asked.clear()
        await rig.reconcile()
        assert connector.fetched == []
        assert getattr(connector, "asked", []) == []
        for ext in names[:50]:
            open_item(rig, ext, "g", "h")
        await rig.reconcile()
        if shape is LargeCalling:
            assert isinstance(connector, LargeCalling)
            assert [sorted(call) for call in connector.asked] == [names[:50]]
            assert connector.fetched == []
        else:
            assert sorted(connector.fetched) == names[:50]
        assert await rig.sees(names[0], "h")
