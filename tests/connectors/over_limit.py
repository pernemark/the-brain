"""An item over the size limit with a real connector (``docs/work/M12-118.md`` criteria 3 and 4).
SYNTHETIC FIXTURES.

:func:`seen_when_not_renamed`: opened to a new reader, he sees it after the same reconcile.
:func:`not_under_its_earlier_name`: renamed and then opened between the listing and the read, the
new reader does not see the name of before, and sees the new one after the next runs.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable
from typing import Any

import psycopg
import pytest

from brain.core.catalog import assets
from tests.connectors.opened_between import before_permissions
from tests.core.engine_support import Rig

Sees = Callable[[], Awaitable[bool]]
Act = Callable[[], Any]


async def _limited(rig: Rig, item: str, limit: int) -> None:
    """From here on nothing over ``limit`` bytes has a text. ``item`` is listed and has none."""
    settings = rig.env.settings.model_copy(update={"max_item_bytes": limit})
    rig.env = dataclasses.replace(rig.env, settings=settings)
    await rig.sync()
    await rig.reconcile()
    assert (await rig.current_revision(item))[1] != "fetched"


async def _name(rig: Rig, item: str) -> tuple[str, str | None, str | None]:
    async with await psycopg.AsyncConnection.connect(rig.url) as conn:
        found = await assets.get(conn, rig.source_id, item)
    assert found is not None
    return found.path, found.title, found.canonical_url


async def seen_when_not_renamed(
    rig: Rig, item: str, sees: Sees, open_: Act, limit: int = 3
) -> None:
    await _limited(rig, item, limit)
    assert not await sees()
    await _act(open_)
    await rig.reconcile()
    assert await sees()


async def not_under_its_earlier_name(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
    connector: type,
    handler: str,
    item: str,
    sees: Sees,
    open_: Act,
    rename: Act,
    touch: Act,
    limit: int = 3,
) -> None:
    """``touch`` gives a sync something to read about the item, under the name of before."""
    await _limited(rig, item, limit)
    assert not await sees()
    old = await _name(rig, item)
    if handler == "sync":
        await _act(touch)

    async def rename_and_open() -> None:
        await _act(rename)
        await _act(open_)

    done = before_permissions(monkeypatch, connector, rename_and_open)
    await (rig.sync() if handler == "sync" else rig.reconcile())
    assert done
    shown = await _name(rig, item) if await sees() else None
    await rig.sync()
    await rig.reconcile()
    assert await sees()
    new = await _name(rig, item)
    renamed = [field for field in range(len(old)) if new[field] != old[field]]
    assert renamed
    if shown is not None:  # each field by itself: no new path beside an old title
        assert all(shown[field] != old[field] for field in renamed)


async def _act(act: Act) -> None:
    result = act()
    if hasattr(result, "__await__"):
        await result
