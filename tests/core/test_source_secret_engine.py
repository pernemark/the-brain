"""Entered credentials through real syncs on PostgreSQL (M13-2 criteria 3 and 4; decisions 3, 4 and
5): the binding still decides, and no configuration and no binding row gives a source another
source's credential. Synthetic values only."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from brain.config import Settings
from brain.core import engine_source
from brain.core.catalog.errors import InvalidInput
from brain.core.secret_refs import NOT_BOUND, Secret
from brain.core.source_secret_names_policy import source_secret_name
from brain.core.source_secrets import store
from tests.core.secret_binding_support import (
    REFUSED,
    bind_names,
    configure,
    force_binding,
    probe,
    probe_rig,
    unbind,
)
from tests.core.source_secret_support import two_directories

pytestmark = pytest.mark.anyio

FIRST = "synthetic-first-value-3b1f"
SECOND = "synthetic-second-value-9a40"


@pytest.fixture
def directories(tmp_path: Path) -> Settings:
    return two_directories(tmp_path)


def paths(directories: Settings) -> dict[str, Any]:
    return {"source_secrets_dir": directories.source_secrets_dir}


async def test_the_binding_decides_when_an_entered_credential_is_read(
    engine_url: str, directories: Settings
) -> None:
    async with probe_rig(engine_url, directories.secrets_dir, **paths(directories)) as rig:
        name = source_secret_name(rig.source_id, "token")
        config = {"base_url": "https://source.invalid/api", "credential_ref": name}
        store(rig.settings, rig.source_id, "token", Secret(FIRST))
        await configure(rig, config)
        await rig.sync()  # stored and referenced, not bound
        await bind_names(rig, name)
        await rig.sync()
        store(rig.settings, rig.source_id, "token", Secret(SECOND))
        await rig.sync()  # the next job reads the new value, with no new binding
        await configure(rig, {**config, "base_url": "https://elsewhere.invalid/api"})
        await rig.sync()
        await bind_names(rig, name)
        await rig.reconcile()
        await unbind(rig)
        await rig.sync()
        read = [f"read:{FIRST}", f"read:{SECOND}"]
        assert probe(rig).outcomes == [REFUSED, *read, REFUSED, f"read:{SECOND}", REFUSED]


async def test_an_entered_credential_the_configuration_does_not_name_is_out_of_reach(
    engine_url: str, directories: Settings
) -> None:
    async with probe_rig(engine_url, directories.secrets_dir, **paths(directories)) as rig:
        used, spare = (source_secret_name(rig.source_id, field) for field in ("token", "spare"))
        for field in ("token", "spare"):
            store(rig.settings, rig.source_id, field, Secret(FIRST))
        digest = await configure(rig, {"credential_ref": used})
        with pytest.raises(InvalidInput):
            await bind_names(rig, used, spare)
        await force_binding(rig, digest, used, spare)
        await rig.sync()
        assert probe(rig).outcomes == [f"read:{FIRST}"]
        reader = probe(rig).sources[0].secrets
        for read in (reader.read, reader._read):
            with pytest.raises(Exception, match=NOT_BOUND):
                read(spare)


async def test_a_source_never_reads_another_source_s_credential(
    engine_url: str, directories: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    """Source A names B's credential, and the file exists. ``bind`` refuses; with the row written
    past ``bind``, nothing is effective and the connector's read is refused."""
    async with probe_rig(engine_url, directories.secrets_dir, **paths(directories)) as rig:
        other = uuid4()
        store(rig.settings, other, "token", Secret(SECOND))
        name = source_secret_name(other, "token")
        digest = await configure(rig, {"credential_ref": name})
        with pytest.raises(InvalidInput):
            await bind_names(rig, name)
        assert await rig.rows("SELECT * FROM source_secret_bindings") == []
        await force_binding(rig, digest, name)
        loaded = await engine_source.load_source(rig.env, rig.source_id)
        assert loaded is not None
        with caplog.at_level(logging.WARNING):
            assert engine_source.bound_names(loaded, rig.settings) == frozenset()
        (line,) = [r for r in caplog.records if r.getMessage() == "source secrets not bound"]
        expected = {"source_id": str(rig.source_id), "unbound": 1, "binding": "partial"}
        assert getattr(line, "fields", None) == expected
        await rig.sync()
        assert probe(rig).outcomes == [REFUSED]
        assert [str(error) for error in probe(rig).errors] == [NOT_BOUND]


async def test_the_engine_s_reader_refuses_it_even_when_the_policy_does_not(
    engine_url: str, directories: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine hands the reader the row's own id: with the policy layer broken, still refused."""
    async with probe_rig(engine_url, directories.secrets_dir, **paths(directories)) as rig:
        other = uuid4()
        store(rig.settings, other, "token", Secret(SECOND))
        name = source_secret_name(other, "token")
        await configure(rig, {"credential_ref": name})
        monkeypatch.setattr(engine_source, "bound_names", lambda *_: frozenset({name}))
        await rig.sync()
        assert probe(rig).outcomes == [REFUSED]
        assert [str(error) for error in probe(rig).errors] == [NOT_BOUND]
