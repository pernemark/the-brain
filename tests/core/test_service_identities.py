"""Service identities and their source scope (M03-1 criteria 5 and 6), on real PostgreSQL.

An unknown or disabled name raises the same error; an empty source set is no sources, never all;
principals are validated before anything is written, and the table refuses whitespace, ``public``
and platform principals written around the module. Synthetic values only.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core import service_identities as si
from brain.core.catalog import sources
from brain.core.principals import Subject, parse_principal
from brain.core.service_identities import (
    InvalidServiceIdentity,
    ServiceIdentity,
    UnknownServiceIdentity,
)

pytestmark = pytest.mark.anyio
AConn = psycopg.AsyncConnection[Any]
P = parse_principal


@pytest.fixture
async def aconn(migrated_database_url: str) -> AsyncIterator[AConn]:
    async with await psycopg.AsyncConnection.connect(
        migrated_database_url, autocommit=True
    ) as conn:
        yield conn


def fresh_name() -> str:
    return "svc-" + uuid4().hex[:20]


async def new_source(conn: AConn) -> UUID:
    return (await sources.upsert(conn, name=f"source-{uuid4()}", connector_type="fake")).id


async def count(conn: AConn, table: str, name: str) -> int:
    query = f"SELECT count(*) FROM {table} WHERE name = %s".encode()
    cursor = await conn.execute(query, (name,))
    row = await cursor.fetchone()
    assert row is not None
    return int(row[0])


# --- criterion 5: load ----------------------------------------------------------------------------


async def test_load_returns_principals_and_sources(aconn: AConn) -> None:
    name = fresh_name()
    one, two = await new_source(aconn), await new_source(aconn)
    await si.upsert(aconn, name, description="synthetic indexer")
    await si.set_principals(aconn, name, ["fake:group/eng", "wiki:group/eng"])
    await si.set_sources(aconn, name, [one, two])
    loaded = await si.load(aconn, name)
    assert loaded == ServiceIdentity(
        name, frozenset({P("fake:group/eng"), P("wiki:group/eng")}), frozenset({one, two})
    )
    subject = loaded.subject()
    assert subject == Subject("service", name, loaded.principals)
    assert P(f"service:name/{name}") in subject.principals
    assert P("public") not in subject.principals


async def test_an_empty_source_set_means_no_sources(aconn: AConn) -> None:
    name = fresh_name()
    await new_source(aconn)  # sources exist; none is in scope
    await si.upsert(aconn, name)
    loaded = await si.load(aconn, name)
    assert loaded.sources == frozenset()
    assert loaded.principals == frozenset()
    await si.set_sources(aconn, name, [await new_source(aconn)])
    await si.set_sources(aconn, name, [])
    assert (await si.load(aconn, name)).sources == frozenset()


async def test_unknown_and_disabled_names_raise_the_same_error(aconn: AConn) -> None:
    name = fresh_name()
    await si.upsert(aconn, name, enabled=False)
    await si.set_sources(aconn, name, [await new_source(aconn)])
    with pytest.raises(UnknownServiceIdentity) as disabled:
        await si.load(aconn, name)
    with pytest.raises(UnknownServiceIdentity) as unknown:
        await si.load(aconn, fresh_name())
    assert str(disabled.value) == str(unknown.value)
    assert name not in str(disabled.value)
    await si.upsert(aconn, name, enabled=True)
    assert (await si.load(aconn, name)).name == name
    await si.upsert(aconn, name, enabled=False)
    with pytest.raises(UnknownServiceIdentity):
        await si.load(aconn, name)


@pytest.mark.parametrize(
    "name", ["", "Svc", "svc ", " svc", "svc\u0435", "\uff53\uff56\uff43", "x" * 33, "a/b", None, 5]
)
async def test_load_of_an_invalid_name_is_unknown(aconn: AConn, name: Any) -> None:
    with pytest.raises(UnknownServiceIdentity):
        await si.load(aconn, name)


async def test_load_is_exact_on_the_name(aconn: AConn) -> None:
    name = fresh_name()
    await si.upsert(aconn, name)
    for variant in (name.upper(), name + "x", name[:-1]):
        with pytest.raises(UnknownServiceIdentity):
            await si.load(aconn, variant)


async def test_set_principals_and_sources_replace_and_are_idempotent(aconn: AConn) -> None:
    name = fresh_name()
    source = await new_source(aconn)
    await si.upsert(aconn, name)
    await si.set_principals(aconn, name, ["fake:group/a", "fake:group/b"])
    await si.set_principals(aconn, name, ["fake:group/b", "fake:group/b"])
    await si.set_sources(aconn, name, [source, source])
    await si.set_sources(aconn, name, [source])
    loaded = await si.load(aconn, name)
    assert loaded.principals == {P("fake:group/b")}
    assert loaded.sources == {source}


async def test_writes_to_an_unknown_identity_are_refused(aconn: AConn) -> None:
    with pytest.raises(UnknownServiceIdentity):
        await si.set_principals(aconn, fresh_name(), ["fake:group/a"])
    with pytest.raises(UnknownServiceIdentity):
        await si.set_sources(aconn, fresh_name(), [])


async def test_an_unknown_source_id_is_refused_and_nothing_changes(aconn: AConn) -> None:
    name = fresh_name()
    source = await new_source(aconn)
    await si.upsert(aconn, name)
    await si.set_sources(aconn, name, [source])
    with pytest.raises(InvalidServiceIdentity) as info:
        await si.set_sources(aconn, name, [source, uuid4()])
    assert str(source) not in str(info.value)
    assert (await si.load(aconn, name)).sources == {source}


@pytest.mark.parametrize("bad", ["not-a-uuid", [str(uuid4())], [None], b"x", 5])
async def test_sources_must_be_uuids(aconn: AConn, bad: Any) -> None:
    name = fresh_name()
    await si.upsert(aconn, name)
    with pytest.raises(InvalidServiceIdentity):
        await si.set_sources(aconn, name, bad)


async def test_deleting_a_source_removes_it_from_the_scope(aconn: AConn) -> None:
    name = fresh_name()
    source = await new_source(aconn)
    await si.upsert(aconn, name)
    await si.set_sources(aconn, name, [source])
    await aconn.execute("DELETE FROM sources WHERE id = %s", (source,))
    assert (await si.load(aconn, name)).sources == frozenset()


@pytest.mark.parametrize("name", ["", "Svc", "svc ", "svc\u0435", "x" * 33, None])
async def test_upsert_refuses_invalid_names(aconn: AConn, name: Any) -> None:
    with pytest.raises(InvalidServiceIdentity):
        await si.upsert(aconn, name)


# --- criterion 6: principals validated by the module, whitespace refused by the table ------------


@pytest.mark.parametrize(
    "principal",
    [
        "",
        "fake:group/a ",
        " fake:group/a",
        "fake:group/a\tb",
        "fake:group/a\u00a0b",
        "fake:group/a\u200bb",
        "fake:group/a,b",
        "FAKE:group/a",
        "fake:group/e\u0301",  # NFD
        "public",
        "service:name/other",
        "user:id/alice",
        "nonsense",
    ],
)
async def test_invalid_principals_are_refused_and_nothing_is_written(
    aconn: AConn, principal: str
) -> None:
    name = fresh_name()
    await si.upsert(aconn, name)
    await si.set_principals(aconn, name, ["fake:group/kept"])
    with pytest.raises(InvalidServiceIdentity) as info:
        await si.set_principals(aconn, name, ["fake:group/ok", principal])
    assert principal not in str(info.value) or not principal
    assert (await si.load(aconn, name)).principals == {P("fake:group/kept")}


class NoDatabase:
    """A connection that must not be used: validation happens before any I/O."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError("the database was touched")


@pytest.mark.parametrize(
    "principal",
    ["public", "service:name/other", "user:id/alice", "fake:group/a ", "FAKE:group/a", ""],
)
async def test_principals_are_validated_before_the_database_is_touched(principal: str) -> None:
    """The module refuses on its own; the column checks are only defence in depth."""
    with pytest.raises(InvalidServiceIdentity):
        await si.set_principals(NoDatabase(), "svc", [principal])  # type: ignore[arg-type]


async def test_a_large_set_is_validated_whole_before_the_database_is_touched() -> None:
    """One wrong principal at the end of many: no row is written for those before it (M13-42)."""
    many = [f"fake:group/{number}" for number in range(5000)]
    with pytest.raises(InvalidServiceIdentity):
        await si.set_principals(NoDatabase(), "svc", [*many, "public"])  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", ["fake:group/a", b"fake:group/a", 5, [None], [P("fake:group/a")]])
async def test_principals_must_be_a_collection_of_strings(aconn: AConn, bad: Any) -> None:
    name = fresh_name()
    await si.upsert(aconn, name)
    with pytest.raises(InvalidServiceIdentity):
        await si.set_principals(aconn, name, bad)


@pytest.mark.parametrize(
    "principal",
    [
        "",
        "fake:group/a b",
        "fake:group/a\tb",
        "fake:group/a\nb",
        "fake:group/a\u00a0b",
        "fake:group/a\u2003b",
        "fake:group/a\u200bb",
        "fake:group/a\u2028b",
        "fake:group/a\u3000b",
        "fake:group/a\ufeffb",
        "fake:group/a\u0085b",
        "public",
        "service:name/x",
        "user:id/x",
        "public:group/x",
    ],
)
async def test_the_table_refuses_what_the_module_would(aconn: AConn, principal: str) -> None:
    """Defence in depth: a write around the module is refused by the column checks."""
    name = fresh_name()
    await si.upsert(aconn, name)
    with pytest.raises(psycopg.errors.CheckViolation):
        await aconn.execute(
            "INSERT INTO service_identity_principals (name, principal) VALUES (%s, %s)",
            (name, principal),
        )


async def test_the_table_accepts_valid_principals(aconn: AConn) -> None:
    name = fresh_name()
    await si.upsert(aconn, name)
    for principal in ("fake:group/åsa", "github:team/org-1/x", "web-1:site/a/b:c"):
        await aconn.execute(
            "INSERT INTO service_identity_principals (name, principal) VALUES (%s, %s)",
            (name, principal),
        )
    assert len((await si.load(aconn, name)).principals) == 3


@pytest.mark.parametrize("stored", ["FAKE:group/a", "fake:group/a,b", "fake:group/e\u0301"])
async def test_a_stored_principal_that_does_not_parse_fails_the_load(
    aconn: AConn, stored: str
) -> None:
    """Written around the module and past the checks: the load fails, never returns less."""
    name = fresh_name()
    await si.upsert(aconn, name)
    await si.set_principals(aconn, name, ["fake:group/ok"])
    await aconn.execute(
        "INSERT INTO service_identity_principals (name, principal) VALUES (%s, %s)",
        (name, stored),
    )
    with pytest.raises(InvalidServiceIdentity):
        await si.load(aconn, name)


async def test_the_table_refuses_an_invalid_name(aconn: AConn) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        await aconn.execute("INSERT INTO service_identities (name) VALUES ('Svc')")


async def test_deleting_an_identity_removes_its_rows(aconn: AConn) -> None:
    name = fresh_name()
    await si.upsert(aconn, name)
    await si.set_principals(aconn, name, ["fake:group/a"])
    await si.set_sources(aconn, name, [await new_source(aconn)])
    await aconn.execute("DELETE FROM service_identities WHERE name = %s", (name,))
    assert await count(aconn, "service_identity_principals", name) == 0
    assert await count(aconn, "service_identity_sources", name) == 0


def test_repr_hides_principals() -> None:
    identity = ServiceIdentity("svc", frozenset({P("fake:group/sentinel-4")}), frozenset())
    assert "sentinel" not in repr(identity)


# --- M13-7: the operator's three functions ------------------------------------------------------


async def test_add_stores_only_what_is_not_there(aconn: AConn) -> None:
    name = fresh_name()
    assert await si.add(aconn, name, description="synthetic") is True
    assert await si.state(aconn, name) == si.IdentityState(True, 0, 0)
    assert (await si.load(aconn, name)).principals == frozenset()
    await si.upsert(aconn, name, description="other", enabled=False)
    assert await si.add(aconn, name) is False
    assert await si.state(aconn, name) == si.IdentityState(False, 0, 0)
    cursor = await aconn.execute(
        "SELECT description FROM service_identities WHERE name = %s", (name,)
    )
    assert await cursor.fetchone() == ("other",)
    with pytest.raises(InvalidServiceIdentity):
        await si.add(aconn, "Not A Name")


async def test_state_counts_what_a_disabled_identity_holds(aconn: AConn) -> None:
    name = fresh_name()
    assert await si.state(aconn, name) is None
    assert await si.state(aconn, "Not A Name\x00") is None
    await si.upsert(aconn, name, enabled=False)
    await si.set_principals(aconn, name, ["fake:group/a", "fake:group/b"])
    await si.set_sources(aconn, name, [await new_source(aconn)])
    found = await si.state(aconn, name)
    assert found == si.IdentityState(False, 2, 1)
    assert found is not None
    assert not found.empty
    assert not si.IdentityState(True, 1, 0).empty
    assert not si.IdentityState(True, 0, 1).empty


async def test_a_locked_state_needs_a_transaction_and_reads_after_the_lock(
    aconn: AConn, migrated_database_url: str
) -> None:
    name = fresh_name()
    await si.upsert(aconn, name)
    with pytest.raises(si.ServiceIdentityError, match="inside a transaction"):
        await si.state(aconn, name, lock=True)
    async with await psycopg.AsyncConnection.connect(
        migrated_database_url, autocommit=True
    ) as other:
        async with aconn.transaction():
            await si.set_principals(aconn, name, ["fake:group/a"])

            async def locked() -> si.IdentityState | None:
                async with other.transaction():
                    return await si.state(other, name, lock=True)

            waits = asyncio.create_task(locked())
            query = "SELECT wait_event_type = 'Lock' FROM pg_stat_activity WHERE pid = %s"
            async with asyncio.timeout(15):
                while True:
                    cursor = await aconn.execute(query, (other.info.backend_pid,))
                    if await cursor.fetchone() == (True,):
                        break
                    await asyncio.sleep(0.01)
                    await aconn.execute("SELECT pg_stat_clear_snapshot()")
        assert await waits == si.IdentityState(True, 1, 0)


async def test_every_gives_all_that_is_stored_of_each_one(aconn: AConn) -> None:
    """``docs/work/M12-84.md``: one that is disabled too, and a principal that ``load`` refuses."""
    names = [fresh_name() for _ in range(3)]
    source = await sources.upsert(aconn, name=fresh_name(), connector_type="fake")
    for name in names:
        await si.upsert(aconn, name, enabled=name != names[1])
    await si.set_principals(aconn, names[1], ["fake:group/a", "fake:group/b"])
    await si.set_sources(aconn, names[1], [source.id])
    await aconn.execute(
        "INSERT INTO service_identity_principals (name, principal) VALUES (%s, 'no-namespace')",
        (names[2],),
    )
    found = [each for each in await si.every(aconn) if each.name in names]
    assert {each.name: each for each in found} == {
        names[0]: si.HeldIdentity(names[0], True, frozenset(), frozenset()),
        names[1]: si.HeldIdentity(
            names[1], False, frozenset({"fake:group/a", "fake:group/b"}), frozenset({source.id})
        ),
        names[2]: si.HeldIdentity(names[2], True, frozenset({"no-namespace"}), frozenset()),
    }
    assert len(found) == 3
    assert "group" not in repr(found)


async def test_is_enabled_is_no_for_whoever_is_not_there(aconn: AConn) -> None:
    await si.upsert(aconn, "on")
    await si.upsert(aconn, "off", enabled=False)
    found = [await si.is_enabled(aconn, name) for name in ("on", "off", "gone", "ON", "")]
    assert found == [True, False, False, False, False]


async def test_set_enabled_changes_the_flag_alone(aconn: AConn) -> None:
    name = fresh_name()
    assert await si.set_enabled(aconn, name, True) is False
    assert await si.state(aconn, name) is None
    await si.upsert(aconn, name)
    await si.set_principals(aconn, name, ["fake:group/a"])
    assert await si.set_enabled(aconn, name, True) is False
    assert await si.set_enabled(aconn, name, False) is True
    assert await si.state(aconn, name) == si.IdentityState(False, 1, 0)
    with pytest.raises(UnknownServiceIdentity):
        await si.load(aconn, name)
    with pytest.raises(InvalidServiceIdentity):
        await si.set_enabled(aconn, name, 1)  # type: ignore[arg-type]
