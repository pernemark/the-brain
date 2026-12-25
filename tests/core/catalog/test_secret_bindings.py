"""``brain.core.catalog.secret_bindings`` (M12-7 criterion 3, and criterion 8's last point) on real
PostgreSQL: ``get``, ``bind`` and its refusals, ``unbind``, the race with ``sources.upsert``.
Synthetic names only."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core.catalog import sources
from brain.core.catalog.errors import InvalidInput
from brain.core.catalog.secret_bindings import Binding, Bound, bind, get, unbind, using
from brain.core.secret_binding_policy import config_digest
from brain.core.source_secret_names_policy import source_secret_name
from tests.core.catalog.removal_support import add_asset

pytestmark = pytest.mark.anyio

AConn = psycopg.AsyncConnection[Any]
CONFIG: dict[str, Any] = {
    "base_url": "https://source.invalid/api",
    "credential_ref": "a_token",
    "sites": [{"site_ref": "b_token"}, {"site_ref": "database_password"}],
}


async def new_source(conn: AConn, config: dict[str, Any] | None = None) -> sources.Source:
    return await sources.upsert(
        conn, name=f"bind-{uuid4()}", connector_type="fake", config=config or CONFIG
    )


def digest_of(row: sources.Source) -> str:
    return config_digest(row.connector_type, row.config)


async def stored(conn: AConn, source_id: UUID) -> tuple[Any, ...] | None:
    cursor = await conn.execute(
        "SELECT config_digest, secret_names, bound_at FROM source_secret_bindings "
        "WHERE source_id = %s",
        (source_id,),
    )
    row = await cursor.fetchone()
    return None if row is None else tuple(row)


async def test_bind_stores_exactly_the_names_and_the_current_digest(aconn: AConn) -> None:
    row = await new_source(aconn)
    assert await get(aconn, row.id) is None
    made = await bind(
        aconn,
        row.id,
        ["a_token", "b_token"],
        expected_config_digest=digest_of(row),
        settings_named=None,
    )
    assert made == Binding(row.id, frozenset({"a_token", "b_token"}), digest_of(row))
    assert await get(aconn, row.id) == made
    found = await stored(aconn, row.id)
    assert found is not None
    assert found[0] == digest_of(row)
    assert sorted(found[1]) == ["a_token", "b_token"]


async def test_a_reserved_name_is_bound_only_to_its_own_source(aconn: AConn) -> None:
    """M13-2 criterion 3, the bind layer alone: another source's entered credential, or a
    malformed ``ui.`` name, is refused with fixed text and nothing is written."""
    created = await new_source(aconn)
    own = source_secret_name(created.id, "token")
    foreign = source_secret_name(uuid4(), "token")
    config = {"a_ref": own, "b_ref": foreign, "c_ref": "ui.x", "d_ref": "a_token"}
    row = await sources.upsert(aconn, name=created.name, connector_type="fake", config=config)

    async def attempt(*names: str) -> Binding:
        return await bind(
            aconn,
            row.id,
            list(names),
            expected_config_digest=digest_of(row),
            settings_named=None,
        )

    for names in ([foreign], ["ui.x"], [own, foreign], ["a_token", "ui.x"]):
        with pytest.raises(InvalidInput) as info:
            await attempt(*names)
        assert str(info.value) == "a reserved name can be bound only to the source it belongs to"
        assert await stored(aconn, row.id) is None
    made = await attempt(own, "a_token")
    assert made.names == {own, "a_token"}  # the table's constraint accepts the name too
    assert await get(aconn, row.id) == made


async def test_a_rebind_replaces_the_list(aconn: AConn) -> None:
    row = await new_source(aconn)
    await bind(
        aconn,
        row.id,
        ["a_token", "b_token"],
        expected_config_digest=digest_of(row),
        settings_named=None,
    )
    await bind(
        aconn, row.id, ("b_token",), expected_config_digest=digest_of(row), settings_named=None
    )
    found = await get(aconn, row.id)
    assert found is not None
    assert found.names == {"b_token"}  # the dropped name is gone


async def test_the_bindings_that_have_one_of_the_names(aconn: AConn) -> None:
    """Current or not, with the time, and none that has none of the names."""
    names = [f"n{uuid4().hex}" for _ in range(3)]
    rows = []
    for held in (names[:2], names[1:], ["a_token"]):
        row = await new_source(aconn, {"refs": [{"a_ref": name} for name in held]})
        await bind(aconn, row.id, held, expected_config_digest=digest_of(row), settings_named=None)
        rows.append(row)
    await sources.upsert(aconn, name=rows[1].name, connector_type="fake", config={})
    wanted = {}
    for row, held in ((rows[0], names[:2]), (rows[1], names[1:])):
        kept = await stored(aconn, row.id)
        assert kept is not None
        wanted[row.id] = Bound(Binding(row.id, frozenset(held), digest_of(row)), kept[2])
    found = await using(aconn, [names[1], "nobody"])
    assert {each.binding.source_id: each for each in found} == wanted
    assert [each.binding.source_id for each in await using(aconn, [names[0]])] == [rows[0].id]
    assert await using(aconn, []) == await using(aconn, ["nobody"]) == []
    assert names[0] not in repr(found)


async def test_unbind_removes_the_row(aconn: AConn) -> None:
    row = await new_source(aconn)
    await bind(
        aconn, row.id, {"a_token"}, expected_config_digest=digest_of(row), settings_named=None
    )
    assert await unbind(aconn, row.id) is True
    assert await get(aconn, row.id) is None
    assert await unbind(aconn, row.id) is False


class Name(str):
    """A ``str`` subclass: not exactly a ``str``."""


REFUSALS: dict[str, tuple[object, str | None]] = {
    "empty": ([], None),
    "65-names": ([f"n{i}" for i in range(65)], None),
    "duplicate": (["a_token", "a_token"], None),
    "not-a-name": (["a/b"], None),
    "dotdot": (["..data"], None),
    "not-a-str": ([42], None),
    "str-subclass": ([Name("a_token")], None),
    "a-bare-string": ("a_token", None),
    "platform-name": (["database_password"], None),  # referenced by CONFIG, still refused
    "not-referenced": (["c_token"], None),
    "stale-digest": (["a_token"], "0" * 64),
    "digest-not-text": (["a_token"], "bytes"),
}


@pytest.mark.parametrize(("names", "digest"), REFUSALS.values(), ids=REFUSALS.keys())
async def test_each_refusal_writes_nothing_and_names_nothing(
    aconn: AConn, names: Any, digest: str | None
) -> None:
    """Mutations 6, 8, 9: without the digest, reference or platform check the bind is written."""
    row = await new_source(aconn)
    current = digest_of(row)
    await bind(aconn, row.id, ["b_token"], expected_config_digest=current, settings_named=None)
    before = await stored(aconn, row.id)
    expected: Any = current if digest is None else digest
    if digest == "bytes":
        expected = current.encode()
    with pytest.raises(InvalidInput) as info:
        await bind(aconn, row.id, names, expected_config_digest=expected, settings_named=None)
    assert await stored(aconn, row.id) == before
    said = f"{info.value} {info.value!r}"
    for text in ("a_token", "b_token", "c_token", "database_password", "..data", current):
        assert text not in said
    assert info.value.__cause__ is None


async def test_binding_an_unknown_source_is_refused(aconn: AConn) -> None:
    missing = uuid4()
    with pytest.raises(InvalidInput, match="does not exist"):
        await bind(
            aconn, missing, ["a_token"], expected_config_digest="0" * 64, settings_named=None
        )
    assert await get(aconn, missing) is None


async def test_an_upsert_of_a_new_configuration_keeps_the_row_and_makes_it_outdated(
    aconn: AConn,
) -> None:
    """Criterion 8: writers of ``sources`` leave ``source_secret_bindings`` untouched."""
    row = await new_source(aconn)
    await bind(
        aconn, row.id, ["a_token"], expected_config_digest=digest_of(row), settings_named=None
    )
    before = await stored(aconn, row.id)
    changed = await sources.upsert(
        aconn,
        name=row.name,
        connector_type="fake",
        config={**CONFIG, "base_url": "https://elsewhere.invalid/api"},
    )
    assert await stored(aconn, row.id) == before
    found = await get(aconn, row.id)
    assert found is not None
    assert found.config_digest != digest_of(changed)


async def test_bind_racing_an_upsert_never_binds_a_digest_the_operator_did_not_state(
    aconn: AConn, connect: Callable[[], Awaitable[AConn]]
) -> None:
    """The bind first: it holds the source row (``FOR NO KEY UPDATE``) until it commits, so the
    upsert of a new configuration on another connection waits, then commits; the binding keeps the
    digest the operator stated and is outdated at once.

    The bind runs inside an outer transaction (it then uses a savepoint), so its lock is held
    while the test watches the upsert. Mutation 7: without the lock the upsert does not wait."""
    row = await new_source(aconn)
    old = digest_of(row)
    binder = await connect()
    writer = await connect()
    async with binder.transaction():
        made = await bind(
            binder, row.id, ["a_token"], expected_config_digest=old, settings_named=None
        )
        upsert = asyncio.create_task(
            sources.upsert(
                writer,
                name=row.name,
                connector_type="fake",
                config={**CONFIG, "base_url": "https://elsewhere.invalid/api"},
            )
        )
        await asyncio.sleep(0.5)
        assert not upsert.done(), "the upsert did not wait for the bind's row lock"
    changed = await asyncio.wait_for(upsert, timeout=10)
    assert made.config_digest == old
    found = await get(aconn, row.id)
    assert found is not None
    assert found.config_digest == old != digest_of(changed)


async def test_bind_does_not_wait_for_a_transaction_that_writes_the_sources_assets(
    aconn: AConn, connect: Callable[[], Awaitable[AConn]]
) -> None:
    """M13-6 decision 15. Mutation: with ``FOR UPDATE`` the bind waits for the foreign key's lock
    of a sync's open batch, which can last for minutes."""
    row = await new_source(aconn)
    syncing = await connect()
    await aconn.execute("SET lock_timeout = '500ms'")
    async with syncing.transaction():
        await add_asset(syncing, row.id)
        await bind(
            aconn, row.id, ["a_token"], expected_config_digest=digest_of(row), settings_named=None
        )
        assert await stored(aconn, row.id) is not None


async def test_bind_after_a_committed_upsert_is_refused(
    aconn: AConn, connect: Callable[[], Awaitable[AConn]]
) -> None:
    """The other order of the race: the upsert first, then the bind with the reviewed digest."""
    row = await new_source(aconn)
    old = digest_of(row)
    writer = await connect()
    await sources.upsert(
        writer, name=row.name, connector_type="fake", config={**CONFIG, "base_url": "x"}
    )
    with pytest.raises(InvalidInput):
        await bind(aconn, row.id, ["a_token"], expected_config_digest=old, settings_named=None)
    assert await get(aconn, row.id) is None


@pytest.mark.parametrize("name", ["database_password", "operator_token", "search_password"])
async def test_bind_refuses_a_platform_secret_the_configuration_references(
    aconn: AConn, name: str
) -> None:
    row = await new_source(aconn, {**CONFIG, "credential_ref": name})
    with pytest.raises(InvalidInput, match="platform secret"):
        await bind(
            aconn, row.id, [name], expected_config_digest=digest_of(row), settings_named=None
        )
    assert await get(aconn, row.id) is None


async def test_bind_refuses_the_settings_named_credential(aconn: AConn) -> None:
    """The embeddings credential a setting names is a platform secret: never bound to a source."""
    row = await new_source(aconn)
    with pytest.raises(InvalidInput, match="platform secret") as info:
        await bind(
            aconn,
            row.id,
            ["a_token"],
            expected_config_digest=digest_of(row),
            settings_named="a_token",
        )
    assert "a_token" not in f"{info.value} {info.value!r}"
    assert await stored(aconn, row.id) is None
    made = await bind(
        aconn, row.id, ["a_token"], expected_config_digest=digest_of(row), settings_named="b_token"
    )
    assert made.names == {"a_token"}
