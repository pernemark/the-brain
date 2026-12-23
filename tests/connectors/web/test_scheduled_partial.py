"""M04-22 criterion 5: the flag reaches ``coverage_sources`` through the engine.

A local static server, real PostgreSQL and object store (``sync_support``). Synthetic pages only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import psycopg
import pytest

from brain.connectors.web.connector import WebConnector
from brain.core import connector_api
from brain.core.catalog import sources

from .crawl_support import status
from .sync_support import (
    PAGES,
    Rig,
    body_of,
    first_pass_pages,
    registered_web,
    rig,
    rows,
    worker,
)
from .test_resumed_pass import run_directly

pytestmark = pytest.mark.anyio


async def note(r: Rig) -> bool:
    found = await rows(
        r.url, "SELECT partial FROM coverage_sources WHERE source_id = %s", r.source.id
    )
    assert len(found) == 1, found
    return bool(found[0][0])


async def reconfigure(r: Rig, **extra: Any) -> None:
    async with await psycopg.AsyncConnection.connect(r.url, autocommit=True) as conn:
        r.source = await sources.upsert(
            conn,
            name=r.source.name,
            connector_type="web",
            config=dict(r.source.config) | extra,
            schedule=None,
            reconcile_schedule=None,
        )


async def test_a_cut_site_is_partial_until_the_budget_is_raised(tmp_path: Path) -> None:
    with registered_web():
        async with rig(tmp_path, config={"max_pages": 3}) as r, worker(r.settings):
            await r.sync_once()
            assert await note(r) is True
            await reconfigure(r, max_pages=100)
            await r.sync_once()
            assert await note(r) is False


async def test_a_503_leaves_the_note_partial_after_a_failed_reconcile(tmp_path: Path) -> None:
    with registered_web():
        pages = first_pass_pages() | {"/flaky": status(503)}
        async with rig(tmp_path, pages=pages) as r, worker(r.settings):
            await r.sync_once()
            assert await note(r) is True
            run = await r.reconcile_once(expect="failed")
            assert run[4]["error_class"] == "CrawlIncomplete"
            assert await note(r) is True


class _Stopped(connector_api.ConnectorError):
    pass


async def test_a_pass_resumed_after_the_page_recovered_ends_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first job stops after its first batch is committed; the next job's new instance
    replays that batch against the recovered page."""
    whole_changes = WebConnector.changes
    calls = 0

    async def stops_after_one(
        self: WebConnector,
        source: connector_api.Source,
        checkpoint: connector_api.Checkpoint | None,
    ) -> connector_api.ChangeBatch:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise _Stopped
        return await whole_changes(self, source, checkpoint)

    monkeypatch.setattr(WebConnector, "changes", stops_after_one)
    with registered_web():
        pages = first_pass_pages() | {"/a": status(503)}
        async with rig(tmp_path, pages=pages) as r:
            with pytest.raises(_Stopped):
                await run_directly(r)
            r.server.put("/a", body_of("a"))
            await run_directly(r)
            assert len(await r.assets()) == len(PAGES)  # all but ``/a``, which no batch reported
            assert await note(r) is True
