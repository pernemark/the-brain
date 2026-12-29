"""A new reader sees no text from before he was let in (``docs/work/M12-100.md`` criteria 1, 2, 4
and 5), over the real ``sync`` and ``reconcile`` handlers and real PostgreSQL.

SYNTHETIC FIXTURES. Every scene for a connector with ``still_gives``, one without it and one with
``permissions_of``. Visibility is asked of ``brain.permissions``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest

from brain.core.connector_api import (
    Change,
    ChangeBatch,
    Checkpoint,
    ConnectorError,
    ItemDenied,
    ItemGone,
    ItemTooLarge,
)
from brain.testing.fake_connector import revision_of
from tests.core.confirm_support import (
    CLEAN,
    KINDS,
    SECRET,
    Callless,
    open_to,
    text_of,
)
from tests.core.engine_support import Rig, make_rig

pytestmark = pytest.mark.anyio
HANDLERS = ("sync", "reconcile")


@pytest.fixture(params=KINDS, ids=lambda kind: kind.__name__.lower())
async def rig(request: pytest.FixtureRequest, engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url, connector_cls=request.param) as made:
        yield made


async def run(rig: Rig, handler: str) -> None:
    await (rig.sync() if handler == "sync" else rig.reconcile())


def clean_and_open(rig: Rig, ext: str) -> None:
    """The source takes the secret out of the item and then lets ``h`` in."""
    rig.backend.change(ext, CLEAN)
    open_to(rig, ext, "g", "h")


def between(rig: Rig, ext: str, act: Callable[[], None], hook: str = "permissions") -> None:
    """``act`` happens once, before the next ``hook`` call for ``ext``."""

    async def happen(external_id: str) -> None:
        if external_id == ext:
            del rig.connector.hooks[hook]
            act()

    rig.connector.hooks[hook] = happen


async def report(rig: Rig, *changes: Change) -> None:
    batch = ChangeBatch(list(changes), Checkpoint(str(len(rig.backend.events))), True)

    async def scripted(source: Any, checkpoint: Any) -> ChangeBatch:
        return batch

    original = rig.connector.changes
    rig.connector.changes = scripted  # type: ignore[method-assign]
    try:
        await rig.sync()
    finally:
        rig.connector.changes = original  # type: ignore[method-assign]


def named(rig: Rig, ext: str, content: bytes, key: str, path: str | None = None) -> Change:
    held = rig.backend.items[ext]
    return Change("changed", ext, key, path=path or held.path, source_revision=revision_of(content))


async def never_the_secret(rig: Rig, ext: str) -> None:
    """``g`` keeps the item; ``h`` sees it only with the clean text."""
    assert await rig.sees(ext, "g")
    if await rig.sees(ext, "h"):
        assert await text_of(rig, ext) == CLEAN


async def all_see_the_clean_text(rig: Rig, ext: str) -> None:
    rig.connector.hooks.clear()
    rig.connector.fail_fetch.clear()
    await rig.sync()
    await rig.reconcile()
    assert await text_of(rig, ext) == CLEAN
    assert [await rig.sees(ext, group) for group in ("g", "h")] == [True, True]


# --- criterion 1: the source takes something out and opens between content and permissions --------


@pytest.mark.parametrize("other", [False, True], ids=["alone", "another is read"])
async def test_at_rest(rig: Rig, other: bool) -> None:
    """Mutations: the question left out; the path or revision not compared; a no recorded as the
    read; a no recorded as ``error``."""
    rig.add("a", SECRET, "g")
    rig.add("b", b"beside", "g")
    await rig.sync()
    if other:
        rig.backend.change("b", b"beside, edited")
    between(rig, "a", lambda: clean_and_open(rig, "a"))
    await rig.reconcile()
    assert not await rig.sees("a", "h")
    await never_the_secret(rig, "a")
    await all_see_the_clean_text(rig, "a")


async def test_in_a_group(rig: Rig) -> None:
    for name in ("a", "b", "c"):
        rig.add(name, SECRET + name.encode(), "g")
    await rig.sync()
    for name in ("b", "c"):
        open_to(rig, name, "g", "h")
    between(rig, "a", lambda: clean_and_open(rig, "a"))
    await rig.reconcile()
    assert not await rig.sees("a", "h")
    await never_the_secret(rig, "a")
    for name in ("b", "c"):  # nothing was taken out of them
        assert await rig.sees(name, "h")
    await all_see_the_clean_text(rig, "a")


@pytest.mark.parametrize("handler", HANDLERS)
@pytest.mark.parametrize("new", [False, True], ids=["changed", "new"])
async def test_fetched_content(rig: Rig, handler: str, new: bool) -> None:
    """Mutations: asked only when the read names somebody new; asked before the permissions; the
    second read left out."""
    if new:
        await rig.sync()
        rig.add("a", SECRET, "g")
    else:
        rig.add("a", b"before", "g")
        await rig.sync()
        rig.backend.change("a", SECRET)
    between(rig, "a", lambda: clean_and_open(rig, "a"))
    await run(rig, handler)
    await never_the_secret(rig, "a")
    assert await rig.sees("a", "h")  # read once more, and confirmed (decision 5)
    await all_see_the_clean_text(rig, "a")


@pytest.mark.parametrize("handler", HANDLERS)
async def test_the_read_names_nobody_new(rig: Rig, handler: str) -> None:
    """Criterion 2: opened, closed and written, fetched, cleaned and opened again."""
    rig.add("a", b"before", "g", "h")
    await rig.sync()
    open_to(rig, "a", "g")
    rig.backend.change("a", SECRET)
    between(rig, "a", lambda: clean_and_open(rig, "a"))
    await run(rig, handler)
    await never_the_secret(rig, "a")
    await all_see_the_clean_text(rig, "a")


@pytest.mark.parametrize("fails", ["error", "denied", "too large"])
async def test_an_event_of_the_stored_revision_whose_fetch_fails(rig: Rig, fails: str) -> None:
    """Mutations: the fetch that failed taken for a yes; the call asked after it; the path written
    without content."""
    rig.add("a", SECRET, "g")
    await rig.sync()
    clean_and_open(rig, "a")
    error = {"error": ConnectorError, "denied": ItemDenied, "too large": ItemTooLarge}[fails]
    rig.connector.fail_fetch["a"] = error("synthetic")
    await report(rig, named(rig, "a", SECRET, "k1"), named(rig, "a", SECRET, "k2"))
    assert not await rig.sees("a", "h")
    assert await rig.sees("a", "g") is (fails != "denied")
    assert await text_of(rig, "a") == SECRET


@pytest.mark.parametrize("state", ["denied", "failed", "too large"])
async def test_an_item_that_is_fetched_again(rig: Rig, state: str) -> None:
    """The item holds wide rights on no text; the next reconcile fetches it, and the source cleans
    and opens it then."""
    rig.add("a", b"before", "g", "h")
    await rig.sync()
    rig.backend.change("a", b"between")
    error = {"denied": ItemDenied, "failed": ConnectorError, "too large": ItemTooLarge}[state]
    rig.connector.fail_fetch["a"] = error("synthetic")
    await rig.sync()
    rig.connector.fail_fetch.clear()
    open_to(rig, "a", "g")
    rig.backend.change("a", SECRET)
    between(rig, "a", lambda: clean_and_open(rig, "a"))
    await rig.reconcile()
    if await rig.sees("a", "h"):
        assert await text_of(rig, "a") != SECRET
    await all_see_the_clean_text(rig, "a")


@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_deleted_item_that_comes_back(rig: Rig, handler: str) -> None:
    rig.add("a", SECRET, "g")
    await rig.sync()
    rig.backend.delete("a")
    await rig.sync()
    rig.add("a", SECRET, "g")
    between(rig, "a", lambda: clean_and_open(rig, "a"))
    await run(rig, handler)
    await never_the_secret(rig, "a")
    await all_see_the_clean_text(rig, "a")


# --- criterion 4: the ordinary days ---------------------------------------------------------------


async def test_opening_without_an_edit_is_seen_after_the_same_reconcile(rig: Rig) -> None:
    names = [f"i{n}" for n in range(5)]
    for name in names:
        rig.add(name, b"text " + name.encode(), "g")
    await rig.sync()
    for name in names:
        open_to(rig, name, "g", "h")
    await rig.reconcile()
    assert all([await rig.sees(name, "h") for name in names])


@pytest.mark.parametrize("handler", HANDLERS)
async def test_one_edit_between_content_and_permissions(rig: Rig, handler: str) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.change("a", b"two")
    between(rig, "a", lambda: rig.backend.change("a", b"three"))
    await run(rig, handler)
    assert await rig.sees("a", "g")
    assert await text_of(rig, "a") == b"three"


async def test_a_file_with_another_content_at_every_read(rig: Rig) -> None:
    """Mutations: ``error`` or nothing in place of those in both; the coverage left as it was."""
    rig.add("a", b"first", "g")
    rig.add("w", b"taken out", "g", "h")
    await rig.sync()
    reads = 0

    async def write(external_id: str) -> None:
        nonlocal reads
        reads += 1
        rig.backend.change(external_id, b"write %d" % reads)

    rig.backend.change("a", b"second")
    rig.backend.change("w", b"newer")
    open_to(rig, "a", "g", "h")
    open_to(rig, "w", "g")
    rig.connector.hooks["permissions"] = write
    for handler in HANDLERS:
        await run(rig, handler)
        assert await rig.sees("a", "g")
        assert not await rig.sees("a", "h")
        assert not await rig.sees("w", "h")
        assert await text_of(rig, "a") == b"first"
    stale = await rig.one(
        "SELECT c.state FROM coverage_items c JOIN assets a ON a.id = c.asset_id "
        "WHERE a.source_id = %s AND a.external_id = %s",
        rig.source_id,
        "a",
    )
    assert stale == "stale"
    rig.connector.hooks.clear()
    await rig.reconcile()
    assert await rig.sees("a", "h")
    assert await text_of(rig, "a") == rig.backend.items["a"].content


@pytest.mark.parametrize("answer", [ItemGone, ItemDenied, ConnectorError])
@pytest.mark.parametrize("handler", HANDLERS)
@pytest.mark.parametrize("at", ["new content", "at rest"])
async def test_what_the_question_of_a_connector_without_the_call_finds(
    engine_url: str, answer: type[Exception], handler: str, at: str
) -> None:
    """Mutations: ``ItemGone`` or ``ItemDenied`` taken for a failed answer."""
    if at == "at rest" and handler == "sync":
        pytest.skip("a sync reads no item at rest without an entry")
    async with make_rig(engine_url, connector_cls=Callless) as rig:
        rig.add("a", b"one", "g")
        await rig.sync()
        if at == "new content":
            rig.backend.change("a", b"two")
            expected_fetches = 1
        else:
            open_to(rig, "a", "g", "h")
            expected_fetches = 0
        fetched = 0

        async def fail(external_id: str) -> None:
            nonlocal fetched
            if fetched == expected_fetches:
                rig.connector.fail_fetch[external_id] = answer("synthetic")
            fetched += 1

        rig.connector.hooks["fetch"] = fail
        await run(rig, handler)
        if answer is ConnectorError:
            assert await rig.sees("a", "g")
            assert not await rig.sees("a", "h")
            assert await text_of(rig, "a") == b"one"
        else:
            assert not await rig.sees("a", "g")
            assert not await rig.sees("a", "h")


# --- criterion 5: at rest and never answered ------------------------------------------------------

RIGHTS = [  # held, given, who is recorded (None: ``error``)
    (("g",), ("g", "h"), ("g",)),
    (("g", "x"), ("g", "h"), ("g",)),
    (("x",), ("h",), None),
    (("g", "h"), ("g",), ("g",)),
    (("g",), ("g",), ("g",)),
    (("public",), ("g",), ("g",)),
    (("g",), ("public",), ("g",)),
]


@pytest.mark.parametrize(("held", "given", "left"), RIGHTS)
async def test_at_rest_and_never_answered(
    rig: Rig,
    held: tuple[str, ...],
    given: tuple[str, ...],
    left: tuple[str, ...] | None,
) -> None:
    def names(groups: tuple[str, ...]) -> list[str]:
        return [g if g == "public" else rig.principal(g) for g in groups]

    rig.add("a", b"one", "g")
    rig.backend.set_permissions("a", names(held))
    await rig.sync()
    rig.backend.set_permissions("a", names(given))
    if isinstance(rig.connector, Callless):
        rig.connector.fail_fetch["a"] = ConnectorError("synthetic")
    else:
        rig.connector.fail_gives = ConnectorError("synthetic")  # type: ignore[attr-defined]
    times = [(await rig.evidence_rows("a"))[-1][2]]
    for _ in range(3):
        await rig.reconcile()
        status, principals = await rig.current_evidence("a")
        if left is None:
            assert (status, principals) == ("error", [])
        else:
            assert (status, sorted(principals)) == ("known", sorted(names(left)))
            times.append((await rig.evidence_rows("a"))[-1][2])
    assert times == sorted(times)
