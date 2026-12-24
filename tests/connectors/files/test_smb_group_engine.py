"""A directory narrowed while a sync has its facts cached, through the real engine on PostgreSQL and
the stand-in (``docs/work/M04-25.md`` criterion 3; D5, D13): a subject that saw the files does not
see them after that sync. Visibility is asked of ``brain.permissions``. The source's secrets are
files of the test's secrets directory, bound to it. Synthetic data only.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from brain.connectors.files import connector
from brain.connectors.files.smb_paths import DESCRIBE
from brain.core.catalog import secret_bindings, sources
from brain.core.engine_env import Env
from brain.core.secret_binding_policy import config_digest
from brain.permissions import evaluator
from brain.permissions.permission_policy import Freshness
from brain.testing import services
from brain.testing.fake_connector import FakeBackend
from brain.testing.fake_content_store import FakeContentStore
from brain.testing.postgres import temporary_database
from tests.connectors.files import smb_support
from tests.connectors.files.engine_rig import AConn, kinds, register
from tests.connectors.files.group_seam import Groups
from tests.connectors.files.nt_encode import EVERYONE
from tests.connectors.files.smb_nt import GROUP, NtArea, nt_area, principal
from tests.core.engine_support import HookedConnector, Rig, StepClock
from tests.permissions.support import scope, user
from tests.worker.support import settings_for

pytestmark = pytest.mark.anyio


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
def area() -> Iterator[NtArea]:
    with nt_area(smb_support.stand_in(), f"h-{uuid.uuid4().hex[:12]}") as made:
        yield made


@asynccontextmanager
async def _smb_rig(
    url: str, area: NtArea, secrets: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Rig]:
    refs = {"username_ref": "smb_user", "password_ref": "smb_password"}
    register(monkeypatch, connector.factory)
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        created = await sources.upsert(
            conn,
            name="smb-engine",
            connector_type=connector.CONNECTOR_TYPE,
            config={**area.source().config, **refs},
        )
        await secret_bindings.bind(
            conn,
            created.id,
            list(refs.values()),
            expected_config_digest=config_digest(created.connector_type, created.config),
            settings_named=None,
        )
    allow = {
        "sources": [str(created.id)],
        "host": area.stand.host,
        "ports": [area.stand.port],
        "networks": ["127.0.0.0/8"],
    }
    settings = settings_for(url, secrets, database_pool_max=4, fetch_allow=[allow])
    for name, value in (("smb_user", area.stand.user), ("smb_password", area.stand.password)):
        (secrets / name).write_text(value)
        (secrets / name).chmod(0o600)
    pool: AsyncConnectionPool[AConn] = AsyncConnectionPool(
        url, min_size=1, max_size=4, timeout=10, open=False
    )
    await pool.open(wait=True)
    try:
        store, clock, fake = FakeContentStore(pool.connection), StepClock(), FakeBackend()
        unused = HookedConnector(fake, connector_type="unused")
        env = Env(settings, pool.connection, store, clock)
        yield Rig(url, settings, pool, store, fake, unused, clock, "files", created.id, env)
    finally:
        await pool.close()


async def _sees(rig: Rig, ext: str, sid: str) -> bool:
    asset_id = (await rig.asset(ext))[0]
    subject = user("reader", principal(sid))
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        decision = await evaluator.decide(
            conn,
            subject,
            scope(rig.source_id, principals=subject),
            asset_id,
            freshness=Freshness(30 * 86_400),
        )
    return decision.visible


async def test_a_directory_narrowed_during_a_group_of_a_sync(
    engine_url: str, tmp_path: Path, area: NtArea, monkeypatch: pytest.MonkeyPatch
) -> None:
    area.directory("d")
    for name in ("d/a", "d/b", "z"):
        area.file(name)
    ids = {name: area.external_id(name) for name in ("d/a", "d/b", "z")}
    async with _smb_rig(engine_url, area, tmp_path / "secrets", monkeypatch) as rig:
        await rig.sync()
        for ext in ids.values():
            assert await _sees(rig, ext, EVERYONE)
        groups = Groups(monkeypatch, smb_support.count_wires(monkeypatch))
        groups.when("\\z", DESCRIBE, lambda: area.grant("d", GROUP))
        await rig.sync()
        assert False in groups.confirmed
        for name in ("d/a", "d/b"):
            assert not await _sees(rig, ids[name], EVERYONE)
            assert await _sees(rig, ids[name], GROUP)
            assert await kinds(rig, ids[name]) == ["added", "changed"]
        assert await _sees(rig, ids["z"], EVERYONE)
        assert await kinds(rig, ids["z"]) == ["added"]
