"""A frozen path to the database does not hold a run past its bound (M12-56, issue #574). Real
PostgreSQL behind ``brain.testing.freezing_proxy``; the app's own pool; synthetic data only. The
numbers in the docstrings are the acceptance criteria of ``docs/work/M12-56.md``.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from brain.core.content_store import ContentStore
from tests.api.frozen_support import Frozen, frozen_app, timed
from tests.api.item_support import Item, item_world
from tests.api.run_support import TEST_ROUTE

pytestmark = pytest.mark.anyio

SCOPE = b"sources WHERE enabled"  # a statement of the run's scope
CATALOG = b"asset_revisions"  # the revision statement of ``read``
DECISION = b"permission_evidence e ON"  # the statement of ``evaluator.decide`` and ``visible_until``
END = b"ROLLBACK"


@dataclass(frozen=True)
class Items:
    url: str
    store: ContentStore
    item: Item


@pytest.fixture
async def items(db_url: str) -> AsyncIterator[Items]:
    async with item_world(db_url) as world:
        yield Items(db_url, world.extraction.store, await world.item())


async def _freeze_in_the_blob(app: Frozen) -> None:
    await app.store.entered.wait()
    app.proxy.freeze()


def _arm(app: Frozen, state: str) -> set[asyncio.Task[None]]:
    """Make the path freeze when the coming run is in ``state``."""
    if state == "blob":
        app.store.stuck = True
        return {asyncio.create_task(_freeze_in_the_blob(app))}
    if state == "before the first statement":
        app.proxy.freeze()
    else:
        texts = {"scope": SCOPE, "statement": CATALOG, "decision": DECISION, "end": END}
        app.proxy.freeze_at(texts[state])
    return set()


def _read(item: Item) -> str:
    return f"/read/{item.asset}"


# name: (state, path, query)
CASES: dict[str, tuple[str, Callable[[Item], str], Callable[[Item], dict[str, str]]]] = {
    "read, waits for its blob": ("blob", _read, lambda item: {}),
    "read, a statement runs": ("statement", _read, lambda item: {}),
    "read, the ending waits": ("end", _read, lambda item: {}),
    "read, the decision of a current revision": ("decision", _read, lambda item: {}),
    "read, the decision of a pinned revision": (
        "decision",
        _read,
        lambda item: {"revision": item.revision},
    ),
    "related, before the first statement": (
        "before the first statement",
        lambda item: f"/related/{item.asset}",
        lambda item: {},
    ),
    "related, the decision": ("decision", lambda item: f"/related/{item.asset}", lambda item: {}),
    "resolve, a statement runs": ("scope", lambda item: TEST_ROUTE, lambda item: {}),
    "resolve, before the first statement": (
        "before the first statement",
        lambda item: TEST_ROUTE,
        lambda item: {},
    ),
    "resolve, the ending waits": ("end", lambda item: TEST_ROUTE, lambda item: {}),
}


async def _one(items: Items, secrets: Path, name: str) -> tuple[int, float, float, int]:
    state, path, query = CASES[name]
    secrets.mkdir()
    async with frozen_app(items.url, secrets, items.store) as app:
        sent = query(items.item)
        assert (await app.get(path(items.item), **sent)).status_code == 200, name
        freezing = _arm(app, state)
        status, seconds = await timed(app.proxy, app.get(path(items.item), **sent))
        for task in freezing:
            await task
        return status, seconds, app.timeouts(), app.factory.open


async def test_every_state_ends_within_the_bound(items: Items, tmp_path: Path) -> None:
    """1 and 2: each way a run can meet the frozen path, all at once, each on an app and a proxy
    of its own: 503, counted, and no connection held."""
    found = await asyncio.gather(
        *(_one(items, tmp_path / str(n), name) for n, name in enumerate(CASES))
    )
    late = {
        name: (status, seconds, counted, held)
        for name, (status, seconds, counted, held) in zip(CASES, found, strict=True)
        if (status, counted, held) != (503, 1, 0) or seconds >= 4.5
    }
    assert not late, late
