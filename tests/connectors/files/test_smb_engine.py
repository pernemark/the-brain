"""One scheduled sync and reconcile of an SMB source through the real composition
(``docs/work/M04-20.md`` criterion 10, "Engine"): real PostgreSQL, the real object store and the
stand-in, with the world, clock and steps of ``test_scheduled``. The source's secrets are files of
the test's secrets directory, bound to it, and ``fetch_allow`` lists the stand-in's address for
it. Nothing is enqueued by hand."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from brain.connectors.files import connector
from brain.core.catalog import secret_bindings, sources
from brain.core.secret_binding_policy import config_digest
from brain.testing import services
from tests.connectors.files import smb_support, test_scheduled
from tests.connectors.files.nt_encode import EVERYONE
from tests.connectors.files.smb_nt import GROUP, NtArea, nt_area, principal
from tests.connectors.files.test_scheduled import World, bucket, own_url
from tests.worker.support import settings_for, store_secrets, until

pytestmark = pytest.mark.anyio
__all__ = ["bucket", "own_url"]  # fixtures
ANYONE = test_scheduled._subject(principal(EVERYONE))
MEMBER = test_scheduled._subject(principal(GROUP))
STRANGER = test_scheduled._subject(principal("S-1-5-21-1-2-3-4004"))


@pytest.fixture
def area() -> Iterator[NtArea]:
    with nt_area(smb_support.stand_in(), f"e-{uuid.uuid4().hex[:12]}") as made:
        yield made


async def _bound_source(url: str, area: NtArea, clock: test_scheduled.Clock) -> sources.Source:
    refs = {"username_ref": "smb_user", "password_ref": "smb_password"}
    config = {**area.source().config, **refs}
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        created = await sources.upsert(
            conn,
            name=f"smb-scheduled-{uuid.uuid4().hex[:8]}",
            connector_type=connector.CONNECTOR_TYPE,
            config=config,
            schedule="* * * * *",
            reconcile_schedule=clock.daily(),
        )
        await secret_bindings.bind(
            conn,
            created.id,
            list(refs.values()),
            expected_config_digest=config_digest(created.connector_type, created.config),
            settings_named=None,
        )
    return created


async def _world(
    url: str,
    store: tuple[str, str],
    secrets: Path,
    area: NtArea,
    monkeypatch: pytest.MonkeyPatch,
) -> World:
    clock, cost = test_scheduled.Clock(), test_scheduled.Cost()
    test_scheduled._patch(monkeypatch, clock, cost)
    created = await _bound_source(url, area, clock)
    allow = {
        "sources": [str(created.id)],
        "host": area.stand.host,
        "ports": [area.stand.port],
        "networks": ["127.0.0.0/8"],
    }
    settings = settings_for(
        url,
        secrets,
        scheduler_tick_seconds=1,
        content_store_endpoint=store[0],
        content_store_bucket=store[1],
        fetch_allow=[allow],
    )
    store_secrets(
        secrets,
        services.require(services.S3_ACCESS_KEY),
        services.require(services.S3_SECRET_KEY),
    )
    for name, value in (("smb_user", area.stand.user), ("smb_password", area.stand.password)):
        (secrets / name).write_text(value)
        (secrets / name).chmod(0o600)
    return World(url, settings, created, clock, cost, set())


async def _visible(world: World) -> tuple[set[str], set[str], set[str]]:
    return (
        await world.visible(ANYONE),
        await world.visible(MEMBER),
        await world.visible(STRANGER),
    )


async def test_a_scheduled_sync_and_reconcile_over_smb(
    own_url: str,
    bucket: tuple[str, str],
    tmp_path: Path,
    area: NtArea,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    area.directory("d")
    names = ("a.txt", "d/b.txt", "gone.txt", "narrow.txt", "keep.txt")
    for name in names:
        area.file(name, data=f"synthetic {name}".encode())
    ids = {name: area.external_id(name) for name in names}
    world = await _world(own_url, bucket, tmp_path / "secrets", area, monkeypatch)

    async def both() -> bool:
        kinds = ("sync", "reconcile")
        return all([await world.runs(kind, "succeeded") >= 1 for kind in kinds])

    async with test_scheduled._running(world) as task:
        await until(both, test_scheduled.BOUND)
        state = await world.state()
        assert {ext: found.path for ext, found in state.items()} == {i: n for n, i in ids.items()}
        for name, ext in ids.items():
            assert state[ext].live
            assert await world.stored_bytes(ext) == f"synthetic {name}".encode()
        assert await _visible(world) == (set(names), set(), set())

        os.rename(area.root / "a.txt", area.root / "a2.txt")
        os.unlink(area.root / "gone.txt")
        area.grant("narrow.txt", GROUP)
        assert not task.done(), "the worker stopped early"
        await world.step("sync")
        after = await world.state()
        assert (after[ids["a.txt"]].path, after[ids["a.txt"]].last_change) == ("a2.txt", "renamed")
        assert not after[ids["gone.txt"]].live
        assert after[ids["gone.txt"]].last_change == "deleted"
        assert after[ids["narrow.txt"]].last_change == "changed"
        for name in ("d/b.txt", "keep.txt"):
            assert after[ids[name]].changes == state[ids[name]].changes
        seen = await _visible(world)
        assert seen == ({"a2.txt", "d/b.txt", "keep.txt"}, {"narrow.txt"}, set())
        await world.step("reconcile")
        # reconcile changes nothing further; each read is a new evidence row (M05-21)
        without = test_scheduled._without_evidence
        assert without(await world.state()) == without(after)
        assert await _visible(world) == seen
