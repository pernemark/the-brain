"""The engine's secret reader (M12-7 criteria 4 and 5) through real syncs and reconciles on
PostgreSQL: only names the operator bound to the current configuration are readable, enforced in
the read function itself; every other case fails closed. Synthetic names and values only."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest

from brain.core import engine_source, secret_refs
from brain.core.catalog import secret_bindings, sources
from brain.core.connector_api import SecretUnavailable
from brain.core.secret_refs import MAX_SECRET_BYTES, NOT_BOUND
from tests.core.engine_support import Rig, make_job
from tests.core.secret_binding_support import (
    REFUSED,
    bind_names,
    configure,
    force_binding,
    probe,
    probe_rig,
    unbind,
)

pytestmark = pytest.mark.anyio

A_VALUE = "synthetic-a-value-71c2"
B_VALUE = "synthetic-b-value-0d9e"
CONFIG: dict[str, Any] = {
    "base_url": "https://source.invalid/api",
    "credential_ref": "a_token",
    "other_ref": "b_token",
}


@pytest.fixture
def secrets_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "secrets"
    directory.mkdir(mode=0o700)
    (directory / "a_token").write_text(A_VALUE + "\n")
    (directory / "b_token").write_text(B_VALUE + "\n")
    (directory / "database_password").write_text("synthetic-platform-value\n")
    (directory / "operator_token").write_text("synthetic-operator-token-" + "0" * 32 + "\n")
    (directory / "search_password").write_text("synthetic-search-password\n")
    return directory


@pytest.fixture
def file_reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every name ``read_secret_file`` is called with."""
    seen: list[str] = []
    real = secret_refs.read_secret_file

    def spy(directory: Path, name: str) -> str:
        seen.append(name)
        return real(directory, name)

    monkeypatch.setattr(secret_refs, "read_secret_file", spy)
    return seen


# --- criterion 4: the bound reader ------------------------------------------------------------


async def test_a_source_reads_its_bound_name_and_nothing_else(
    engine_url: str, secrets_dir: Path, file_reads: list[str]
) -> None:
    """Mutation 4: a read function that checks nothing reads ``b_token`` through ``_read``."""
    async with probe_rig(engine_url, secrets_dir) as rig:
        await configure(rig, CONFIG)
        await bind_names(rig, "a_token")
        await rig.sync()
        assert probe(rig).outcomes == ["read:" + A_VALUE]
        source = probe(rig).sources[0]
        with pytest.raises(SecretUnavailable) as info:
            source.secrets.read("b_token")
        assert str(info.value) == NOT_BOUND
        with pytest.raises(SecretUnavailable) as direct:
            source.secrets._read("b_token")  # decision 4: no more than `read`
        assert str(direct.value) == NOT_BOUND
        assert file_reads == ["a_token"]  # no filesystem call for b_token


async def test_reconcile_builds_the_same_bound_reader(
    engine_url: str, secrets_dir: Path, file_reads: list[str]
) -> None:
    async with probe_rig(engine_url, secrets_dir) as rig:
        await configure(rig, CONFIG)
        await bind_names(rig, "a_token")
        await rig.reconcile()
        assert probe(rig).outcomes == ["read:" + A_VALUE]
        with pytest.raises(SecretUnavailable):
            probe(rig).sources[0].secrets._read("b_token")
        await unbind(rig)
        await rig.reconcile()
        assert probe(rig).outcomes == ["read:" + A_VALUE, REFUSED]
        assert file_reads == ["a_token"]


async def test_the_engine_source_has_no_default_bound(secrets_dir: Path) -> None:
    """Mutation 5: a default for ``bound`` lets this call build a reader."""
    from brain.config import Settings

    settings = Settings(secrets_dir=secrets_dir)
    with pytest.raises(TypeError):
        secret_refs.file_secret_reader(settings, source_id=uuid4())  # type: ignore[call-arg]
    with pytest.raises(TypeError):  # M13-2 decision 3: nor one that does not know its source
        secret_refs.file_secret_reader(settings, bound=frozenset())  # type: ignore[call-arg]


# --- criterion 5: fail closed -------------------------------------------------------------------


async def test_a_no_binding_row_means_no_secret(
    engine_url: str, secrets_dir: Path, file_reads: list[str]
) -> None:
    """(a) The configuration references the name and the file exists: still refused."""
    async with probe_rig(engine_url, secrets_dir) as rig:
        await configure(rig, CONFIG)
        await rig.sync()
        assert probe(rig).outcomes == [REFUSED]
        assert [str(e) for e in probe(rig).errors] == [NOT_BOUND]
        assert file_reads == []


async def test_a_configuration_change_voids_the_binding_until_bound_again(
    engine_url: str, secrets_dir: Path
) -> None:
    """(b) One value of a non-``*_ref`` key changes: refused; after ``bind``: read."""
    async with probe_rig(engine_url, secrets_dir) as rig:
        await configure(rig, CONFIG)
        await bind_names(rig, "a_token")
        await configure(rig, {**CONFIG, "base_url": "https://elsewhere.invalid/api"})
        await rig.sync()
        assert probe(rig).outcomes == [REFUSED]
        await bind_names(rig, "a_token")
        await rig.sync()
        assert probe(rig).outcomes == [REFUSED, "read:" + A_VALUE]


@pytest.mark.parametrize(
    "platform_name", ["database_password", "operator_token", "search_password"]
)
async def test_a_bound_platform_name_is_never_read(
    engine_url: str, secrets_dir: Path, file_reads: list[str], platform_name: str
) -> None:
    """(c) A row bypassing ``bind`` names a platform secret, which the configuration
    references: refused, and ``read_secret_file`` is never called for it."""
    async with probe_rig(engine_url, secrets_dir) as rig:
        digest = await configure(rig, {**CONFIG, "credential_ref": platform_name})
        await force_binding(rig, digest, platform_name, "b_token")
        await rig.sync()
        assert probe(rig).outcomes == [REFUSED]
        source = probe(rig).sources[0]
        with pytest.raises(SecretUnavailable):
            source.secrets._read(platform_name)
        assert source.secrets.read("b_token").reveal() == B_VALUE
        assert platform_name not in file_reads


async def test_the_settings_named_platform_secret_is_never_a_source_secret(
    engine_url: str, secrets_dir: Path, file_reads: list[str]
) -> None:
    """The embeddings credential (named by a setting) is a platform secret too (drift: M08-1)."""
    async with probe_rig(
        engine_url,
        secrets_dir,
        embeddings_credential_ref="a_token",
    ) as rig:
        digest = await configure(rig, CONFIG)
        await force_binding(rig, digest, "a_token")
        await rig.sync()
        assert probe(rig).outcomes == [REFUSED]
        assert file_reads == []
        loaded = await engine_source.load_source(rig.env, rig.source_id)
        assert loaded is not None
        # The effective set excludes it on its own, not only the reader's refusal.
        assert engine_source.bound_names(loaded, rig.settings) == frozenset()


async def test_a_failing_binding_read_fails_the_job_without_fallback(
    engine_url: str, secrets_dir: Path, monkeypatch: pytest.MonkeyPatch, file_reads: list[str]
) -> None:
    """(d) Mutation 11: falling back to the referenced names would read ``a_token``."""
    async with probe_rig(engine_url, secrets_dir) as rig:
        await configure(rig, CONFIG)
        await bind_names(rig, "a_token")

        async def broken(*_: Any) -> None:
            raise psycopg.OperationalError("injected")

        monkeypatch.setattr(engine_source, "get_binding", broken)
        with pytest.raises(psycopg.OperationalError):
            await rig.sync()
        with pytest.raises(psycopg.OperationalError):
            await rig.reconcile()
        assert probe(rig).outcomes == []
        assert file_reads == []
        assert await rig.runs() == []  # failed before the run started; the queue retries it


@pytest.mark.parametrize("case", ["missing", "empty", "oversized", "directory"])
async def test_a_bound_name_whose_file_is_unusable_is_unavailable(
    engine_url: str, secrets_dir: Path, case: str
) -> None:
    """(e) Bound and referenced, but the file cannot be read: ``SecretUnavailable`` as before."""
    target = secrets_dir / "a_token"
    target.unlink()
    if case == "empty":
        target.write_text("")
    elif case == "oversized":
        target.write_text("x" * (MAX_SECRET_BYTES + 1))
    elif case == "directory":
        target.mkdir()
    async with probe_rig(engine_url, secrets_dir) as rig:
        await configure(rig, CONFIG)
        await bind_names(rig, "a_token")
        await rig.sync()
        assert probe(rig).outcomes == [REFUSED]
        assert str(probe(rig).errors[0]) != NOT_BOUND


async def test_unbind_between_two_runs_refuses_the_second(
    engine_url: str, secrets_dir: Path
) -> None:
    """(f)"""
    async with probe_rig(engine_url, secrets_dir) as rig:
        await configure(rig, CONFIG)
        await bind_names(rig, "a_token")
        await rig.sync()
        await unbind(rig)
        await rig.sync()
        assert probe(rig).outcomes == ["read:" + A_VALUE, REFUSED]


async def test_a_recreated_source_starts_unbound(engine_url: str, secrets_dir: Path) -> None:
    """(g) Deleted with its row, recreated under the same name and configuration: refused until
    bound."""
    from brain.core import ingest

    async with probe_rig(engine_url, secrets_dir) as rig:
        await configure(rig, CONFIG)
        await bind_names(rig, "a_token")
        async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
            old = await sources.get(conn, rig.source_id)
            assert old is not None
            await conn.execute("DELETE FROM sources WHERE id = %s", (rig.source_id,))
            again = await sources.upsert(
                conn, name=old.name, connector_type=old.connector_type, config=CONFIG
            )
        assert again.id != old.id
        assert await rig.rows("SELECT * FROM source_secret_bindings") == []
        await ingest.sync(rig.env, make_job("sync", again.id))
        assert probe(rig).outcomes == [REFUSED]
        await bind_names(rig, "a_token", source_id=again.id)
        await ingest.sync(rig.env, make_job("sync", again.id))
        assert probe(rig).outcomes == [REFUSED, "read:" + A_VALUE]


# --- decision 7 and mutation 10: one snapshot for the row and its binding ----------------------


async def test_the_binding_is_read_in_the_source_rows_snapshot(
    engine_url: str, secrets_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between the engine's two reads, the configuration changes and the operator binds the new
    one (both committed). In one REPEATABLE READ snapshot the engine sees the old row with the old
    binding, a consistent pair, and reads the file; then it sees the new pair, and goes on with that
    (M12-66). Mutation 10: reading the binding outside the row's snapshot pairs the old row with the
    new binding, which is outdated for it: refused, and nothing is looked at again."""
    async with probe_rig(engine_url, secrets_dir) as rig:
        await configure(rig, CONFIG)
        await bind_names(rig, "a_token")
        real = secret_bindings.get  # what the engine imports as get_binding
        elsewhere = "https://elsewhere.invalid/api"
        todo = [elsewhere]

        async def change_between(conn: Any, source_id: Any) -> Any:
            if todo:
                await configure(rig, {**CONFIG, "base_url": todo.pop()})
                await bind_names(rig, "a_token")
            return await real(conn, source_id)

        monkeypatch.setattr(engine_source, "get_binding", change_between)
        await rig.sync()
        assert probe(rig).outcomes == ["read:" + A_VALUE]
        assert [each.config["base_url"] for each in probe(rig).sources] == [elsewhere]


async def test_the_job_start_line_counts_unbound_names_and_names_none(
    engine_url: str, secrets_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Criterion 6's log line: ``unbound`` is a count, ``binding`` the reason; mutation 12."""
    async with probe_rig(engine_url, secrets_dir) as rig:
        await configure(rig, CONFIG)
        with caplog.at_level(logging.DEBUG):
            await rig.sync()  # none
            await bind_names(rig, "a_token")
            await rig.sync()  # partial
            await configure(rig, {**CONFIG, "base_url": "https://elsewhere.invalid/api"})
            await rig.sync()  # outdated
            await bind_names(rig, "a_token", "b_token")
            await rig.sync()  # nothing to say
        lines = [r for r in caplog.records if r.getMessage() == "source secrets not bound"]
        fields = [getattr(r, "fields", None) for r in lines]
        assert fields == [
            {"source_id": str(rig.source_id), "unbound": 2, "binding": "none"},
            {"source_id": str(rig.source_id), "unbound": 1, "binding": "partial"},
            {"source_id": str(rig.source_id), "unbound": 2, "binding": "outdated"},
        ]
        for record in caplog.records:
            said = f"{record.getMessage()} {record.args} {vars(record)}"
            assert "a_token" not in said
            assert "b_token" not in said


async def test_a_rig_without_secrets_still_runs(rig: Rig) -> None:
    """A source with no ``*_ref`` key needs no binding and logs nothing about one."""
    rig.add("a")
    await rig.sync()
    assert (await rig.runs())[0][1] == "succeeded"
