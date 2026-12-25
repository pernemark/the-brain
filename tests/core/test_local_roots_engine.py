"""The operator's local roots through the engine, on real PostgreSQL (M04-16 criterion 4).

A fake connector checks its configured ``root`` with ``source.local_roots.check`` before any
(simulated) I/O, as a local-path connector must (connector items, rule 20). Synthetic paths only;
none of them is opened.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import psycopg
import pytest

from brain.core import engine_source
from brain.core.catalog import sources
from brain.core.connector_api import (
    ChangeBatch,
    Checkpoint,
    Discovery,
    LocalRootRefused,
    LocalRoots,
    Source,
)
from tests.core.engine_support import HookedConnector, Rig, make_rig

pytestmark = pytest.mark.anyio

ALLOWED = "/srv/brain-test/share"
OTHER = "/data/brain-test/other"
OUTSIDE = "/srv/brain-test/shared/LEAK-CANARY-PATH"


class RootChecking(HookedConnector):
    """Checks ``config["root"]`` on every listing call, before it reads the fake backend."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.views: list[LocalRoots] = []

    def _check(self, source: Source) -> None:
        self.views.append(source.local_roots)
        source.local_roots.check(source.config.get("root"))

    async def discover(self, source: Source) -> Discovery:
        self._check(source)
        found: Discovery = await super().discover(source)
        return found

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        self._check(source)
        return await super().changes(source, checkpoint)


async def set_root(rig: Rig, root: str) -> None:
    await rig.rows(
        "UPDATE sources SET config = %s::jsonb WHERE id = %s",
        json.dumps({"root": root}),
        rig.source_id,
    )


async def state(rig: Rig) -> list[tuple[Any, ...]]:
    """Every asset of the rig's source with its deletion mark and current revision."""
    return await rig.rows(
        "SELECT external_id, deleted_at IS NOT NULL, path, current_revision_id, "
        "current_evidence_id FROM assets WHERE source_id = %s ORDER BY external_id",
        rig.source_id,
    )


def refusal_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == "local root refused"]


# --- source_for builds the view from the settings, for every connector type ---------------------


@pytest.mark.parametrize("connector_type", ["files", "github", "web", "zz-unregistered"])
async def test_source_for_carries_the_settings_roots(engine_url: str, connector_type: str) -> None:
    async with make_rig(engine_url, local_roots=[ALLOWED, OTHER]) as rig:
        async with await psycopg.AsyncConnection.connect(engine_url, autocommit=True) as conn:
            row = await sources.upsert(
                conn, name=f"any-{connector_type}", connector_type=connector_type
            )
        loaded = await engine_source.load_source(rig.env, row.id)
        assert loaded is not None
        source = await engine_source.source_for(loaded, rig.settings)
        view = source.local_roots
        assert type(view) is LocalRoots
        assert view.source_id == row.id
        for path in (ALLOWED, ALLOWED + "/a", OTHER, OTHER + "/b/c"):
            assert view.allows(path), path
        for path in ("/srv/brain-test", "/srv/brain-test/shared", "/data", "/", "/etc/passwd"):
            assert not view.allows(path), path
        assert repr(view) == "<LocalRoots 2 roots>"


async def test_source_for_without_the_setting_allows_nothing(engine_url: str) -> None:
    async with make_rig(engine_url) as rig:
        loaded = await engine_source.load_source(rig.env, rig.source_id)
        assert loaded is not None
        view = (await engine_source.source_for(loaded, rig.settings)).local_roots
        assert not view.allows(ALLOWED)
        assert view.source_id == rig.source_id


# --- a connector that checks its root ----------------------------------------------------------


async def test_an_allowed_root_syncs_and_reconciles(engine_url: str) -> None:
    async with make_rig(engine_url, connector_cls=RootChecking, local_roots=[ALLOWED]) as rig:
        await set_root(rig, ALLOWED + "/team")
        rig.add("a", b"one")
        rig.add("b", b"two")
        await rig.sync()
        await rig.reconcile()
        assert [(r[0], r[1]) for r in await rig.runs()] == [
            ("backfill", "succeeded"),
            ("reconcile", "succeeded"),
        ]
        assert [row[:2] for row in await state(rig)] == [("a", False), ("b", False)]
        assert await rig.sees("a")


async def test_a_root_outside_the_list_fails_sync_and_reconcile_and_changes_nothing(
    engine_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    async with make_rig(engine_url, connector_cls=RootChecking, local_roots=[ALLOWED]) as rig:
        await set_root(rig, ALLOWED)
        rig.add("a", b"one")
        rig.add("b", b"two")
        await rig.sync()
        before = await state(rig)
        checkpoint = await rig.checkpoint()
        # What a sync or reconcile that ran would change: a new revision, a deletion, a new item.
        rig.backend.change("a", b"one again")
        rig.backend.remove("b")
        rig.add("c", b"three")
        await set_root(rig, OUTSIDE)
        caplog.set_level(logging.INFO)

        with pytest.raises(LocalRootRefused) as synced:
            await rig.sync()
        with pytest.raises(LocalRootRefused) as reconciled:
            await rig.reconcile()
        for raised in (synced, reconciled):
            assert str(raised.value) == "the local path is not under an allowed local root"

        assert await state(rig) == before
        assert await rig.checkpoint() == checkpoint
        assert [(r[0], r[1], r[2]) for r in (await rig.runs())[1:]] == [
            ("incremental", "failed", {"error_class": "LocalRootRefused"}),
            ("reconcile", "failed", {"error_class": "LocalRootRefused"}),
        ]
        assert await rig.sees("b")  # not deleted, still visible as before

        # One line per job, with the source id and no path.
        records = refusal_records(caplog)
        assert len(records) == 2
        for record in records:
            assert record.fields == {"source_id": str(rig.source_id)}  # type: ignore[attr-defined]
        assert "LEAK-CANARY" not in caplog.text
        assert "brain-test" not in caplog.text
        assert all("LEAK-CANARY" not in str(r.__dict__) for r in caplog.records)

        # Each job had its own view, built for this source.
        assert isinstance(rig.connector, RootChecking)
        assert {view.source_id for view in rig.connector.views} == {rig.source_id}

        await set_root(rig, ALLOWED)
        await rig.sync()
        await rig.reconcile()
        assert [row[:2] for row in await state(rig)] == [("a", False), ("b", True), ("c", False)]


@pytest.mark.parametrize(
    "root",
    [
        "/srv/brain-test/shared",  # a sibling with a shared prefix
        "/srv/brain-test",  # the parent
        ALLOWED + "/../other",  # not canonical
        ALLOWED + "/",  # trailing slash
        "/SRV/brain-test/share",  # case variant
        "relative/share",
    ],
)
async def test_a_root_not_under_the_list_fails_the_sync(engine_url: str, root: str) -> None:
    async with make_rig(engine_url, connector_cls=RootChecking, local_roots=[ALLOWED]) as rig:
        await set_root(rig, root)
        rig.add("a")
        with pytest.raises(LocalRootRefused):
            await rig.sync()
        assert await state(rig) == []
        assert await rig.runs() == [("backfill", "failed", {"error_class": "LocalRootRefused"})]


async def test_without_the_setting_every_root_fails(engine_url: str) -> None:
    async with make_rig(engine_url, connector_cls=RootChecking) as rig:
        await set_root(rig, ALLOWED)
        rig.add("a")
        with pytest.raises(LocalRootRefused):
            await rig.sync()
        assert await state(rig) == []
