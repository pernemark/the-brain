"""The scene of ``docs/work/M12-100.md`` amendment, point 7, for a file share: a file is moved out
of a closed folder and no ``fetch`` of it brings content, for an error or for a size over a limit.
Synthetic data only.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from brain.core.connector_api import ConnectorError
from brain.permissions import evaluator
from brain.permissions.permission_policy import Freshness
from tests.core.engine_support import Rig
from tests.permissions.support import scope, user

FAILURES = ["error", "over the size"]


async def sees(rig: Rig, ext: str, *principals: str) -> bool:
    asset_id = (await rig.asset(ext))[0]
    subject = user("reader", *principals)
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        decision = await evaluator.decide(
            conn,
            subject,
            scope(rig.source_id, principals=subject),
            asset_id,
            freshness=Freshness(30 * 86_400),
        )
    return decision.visible


async def place(rig: Rig, ext: str) -> tuple[Any, ...]:
    """The path, title and link that are stored."""
    found = await rig.rows(
        "SELECT a.path, a.title, a.canonical_url FROM assets a "
        "WHERE a.source_id = %s AND a.external_id = %s",
        rig.source_id,
        ext,
    )
    return found[0]


def fail_fetch(rig: Rig, connector: Any, monkeypatch: pytest.MonkeyPatch, why: str) -> Any:
    """From now on no ``fetch`` brings content; returns how to end that."""
    if why == "error":
        real = connector.fetch

        async def failing(self: Any, source: Any, ref: Any) -> Any:
            raise ConnectorError("synthetic")

        monkeypatch.setattr(connector, "fetch", failing)
        return lambda: monkeypatch.setattr(connector, "fetch", real)
    before = rig.env
    settings = before.settings.model_copy(update={"max_item_bytes": 1})
    rig.env = dataclasses.replace(before, settings=settings)

    def restore() -> None:
        rig.env = before

    return restore


async def moved_and_not_fetched(
    rig: Rig,
    connector: Any,
    monkeypatch: pytest.MonkeyPatch,
    *,
    ext: str,
    move: Callable[[], object],
    former: tuple[str, ...],
    new: tuple[str, ...],
    handler: str,
    why: str,
) -> None:
    """``handler`` sync: a sync and two reconciles; reconcile: two reconciles, no sync."""
    await rig.sync()
    await rig.reconcile()
    held = await place(rig, ext)
    assert await sees(rig, ext, *former)
    assert not await sees(rig, ext, *new)
    move()
    restore = fail_fetch(rig, connector, monkeypatch, why)
    runs = [rig.sync] if handler == "sync" else []
    for run in [*runs, rig.reconcile, rig.reconcile]:
        await run()
        assert await place(rig, ext) == held  # path, title and link are of one fetch
        assert not await sees(rig, ext, *new)
        if handler == "reconcile":
            assert await sees(rig, ext, *former)
    restore()
    await rig.sync()
    await rig.reconcile()
    assert await sees(rig, ext, *new)
    assert await sees(rig, ext, *former)
    assert all(now != then for now, then in zip(await place(rig, ext), held, strict=True) if then)
