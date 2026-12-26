"""Sources and collections (criterion 1: ``config`` holds no secrets; writes are idempotent)."""

from __future__ import annotations

import ast
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from brain.core.catalog import source_config_policy, sources
from brain.core.catalog.errors import CatalogError, InvalidInput, SourceConflict, SourceRemoved
from brain.core.catalog.source_removal import remove
from tests.core.catalog.conftest import AConn

pytestmark = pytest.mark.anyio

SRC = Path(sources.__file__).parents[3]


async def count(conn: AConn, query: str, *params: Any) -> int:
    cursor = await conn.execute(query.encode(), params)
    row = await cursor.fetchone()
    assert row is not None
    return int(row[0])


async def test_upsert_creates_a_source(aconn: AConn) -> None:
    name = f"s-{uuid4()}"
    created = await sources.upsert(
        aconn,
        name=name,
        connector_type="fake",
        config={"base": "local", "credential_ref": "fake_token"},
        schedule="every 15m",
        reconcile_schedule="daily",
    )
    assert created.name == name
    assert created.config == {"base": "local", "credential_ref": "fake_token"}
    assert (created.schedule, created.reconcile_schedule, created.enabled) == (
        "every 15m",
        "daily",
        True,
    )
    assert created.created_at.tzinfo is not None
    assert await sources.get(aconn, created.id) == created
    assert await sources.get_by_name(aconn, name) == created


async def test_upsert_twice_leaves_one_source_with_the_same_id(aconn: AConn) -> None:
    name = f"s-{uuid4()}"
    first = await sources.upsert(aconn, name=name, connector_type="fake", config={"a": 1})
    second = await sources.upsert(aconn, name=name, connector_type="fake", config={"a": 1})
    assert second.id == first.id
    assert second.created_at == first.created_at
    assert await count(aconn, "SELECT count(*) FROM sources WHERE name = %s", name) == 1


async def test_upsert_updates_the_settings_and_moves_updated_at(aconn: AConn) -> None:
    name = f"s-{uuid4()}"
    first = await sources.upsert(aconn, name=name, connector_type="fake", config={"a": 1})
    changed = await sources.upsert(
        aconn, name=name, connector_type="fake", config={"a": 2}, enabled=False, schedule="hourly"
    )
    assert changed.id == first.id
    assert (changed.config, changed.enabled, changed.schedule) == ({"a": 2}, False, "hourly")
    assert changed.updated_at > first.updated_at
    assert changed.created_at == first.created_at


@pytest.mark.parametrize("ahead", ["0", "1 hour"], ids=["the same now()", "an earlier now()"])
async def test_each_change_has_a_later_time_than_the_one_before(aconn: AConn, ahead: str) -> None:
    """Two changes in one transaction have the same ``now()``, and one that began before the other
    has an earlier one (``docs/work/M13-41.md`` decision 8)."""
    name = f"s-{uuid4()}"
    async with aconn.transaction():
        source = await sources.upsert(aconn, name=name, connector_type="fake", config={})
        await aconn.execute(
            "UPDATE sources SET updated_at = now() + %s::interval WHERE id = %s", (ahead, source.id)
        )

        async def time() -> datetime:
            found = await sources.get(aconn, source.id)
            assert found is not None
            return found.updated_at

        async def edit(page: int) -> None:
            await sources.upsert(aconn, name=name, connector_type="fake", config={"page": page})

        times = [await time()]
        for change in (
            lambda: edit(1),
            lambda: edit(2),
            lambda: sources.disable(aconn, source.id),
            lambda: edit(3),
            lambda: sources.disable_every(aconn),
            lambda: remove(aconn, source.id),
        ):
            await change()
            times.append(await time())
        assert times == sorted(set(times)), times


async def test_a_different_connector_type_for_a_name_is_refused_and_changes_nothing(
    aconn: AConn,
) -> None:
    name = f"s-{uuid4()}"
    first = await sources.upsert(aconn, name=name, connector_type="fake", config={"a": 1})
    with pytest.raises(SourceConflict):
        await sources.upsert(aconn, name=name, connector_type="other", config={"a": 2})
    assert await sources.get(aconn, first.id) == first


@pytest.mark.parametrize(
    "config",
    [
        {"password": "sentinel"},
        {"token": "sentinel"},
        {"api_key": "sentinel"},
        {"apiKey": "sentinel"},
        {"client_secret": "sentinel"},
        {"private-key": "sentinel"},
        {"credentials": "sentinel"},
        {"nested": {"deep": {"Password": "sentinel"}}},
        {"items": [{"access_token": "sentinel"}]},
    ],
)
async def test_config_with_secret_looking_keys_is_refused(
    aconn: AConn, config: dict[str, Any]
) -> None:
    name = f"s-{uuid4()}"
    with pytest.raises(InvalidInput) as info:
        await sources.upsert(aconn, name=name, connector_type="fake", config=config)
    assert "sentinel" not in str(info.value)
    assert await sources.get_by_name(aconn, name) is None


async def test_credential_references_are_allowed(aconn: AConn) -> None:
    config = {"credential_ref": "a", "token_ref": "b", "nested": {"secret_ref": "c"}}
    created = await sources.upsert(aconn, name=f"s-{uuid4()}", connector_type="fake", config=config)
    assert created.config == config


# --- M02-2 amendment 7: the widened secret-key refusal -------------------------------------------

WIDENED_REFUSALS = [
    {"Authorization": "sentinel"},
    {"authorization": "sentinel"},
    {"bearer": "sentinel"},
    {"bearerValue": "sentinel"},
    {"passphrase": "sentinel"},
    {"pwd": "sentinel"},
    {"db.pwd": "sentinel"},
    {"auth": "sentinel"},
    {"authToken": "sentinel"},
    {"basic-auth": "sentinel"},
    {"access_key": "sentinel"},
    {"accessKey": "sentinel"},
    {"AWSAccessKeyId": "sentinel"},
    {"APIKey": "sentinel"},
    {"api.key": "sentinel"},
    {"privateKey": "sentinel"},
    {"apikey": "sentinel"},
    {"credential": "sentinel"},
    {"mytoken": "sentinel"},  # still refused by the M02-1 substring rule
    {"\uff34\uff2f\uff2b\uff25\uff2e": "sentinel"},  # fullwidth TOKEN
    {"t\u043eken": "sentinel"},  # Cyrillic o
    {"pass word": "sentinel"},
    {"": "sentinel"},
    {"token_ref": "sentinel/secret+value=="},  # a secret value under a *_ref key
    {"credential_ref": "sentinel secret value"},
    {"credential_ref": "../sentinel"},
    {"credential_ref": ""},
    {"credential_ref": 42},
    {"credential_ref": None},
    {"credential_ref": {"nested": "sentinel"}},
    {"Token_REF": "fake-app.key"},  # only a lower-case _ref suffix names a secret
    {"credential_Ref": "fake_token"},
    {"nested": {"API_REF": "fake_token"}},
    {"nested": {"deep": [{"Authorization": "sentinel"}]}},
    {"nested": {"secret_ref": "sentinel value with spaces"}},
]


@pytest.mark.parametrize("config", WIDENED_REFUSALS)
def test_widened_secret_keys_are_refused_before_any_write(config: dict[str, Any]) -> None:
    with pytest.raises(InvalidInput) as info:
        source_config_policy.check_config(config)
    assert "sentinel" not in str(info.value)


@pytest.mark.parametrize("config", WIDENED_REFUSALS[:3] + WIDENED_REFUSALS[-9:])
async def test_widened_secret_keys_write_no_source(aconn: AConn, config: dict[str, Any]) -> None:
    name = f"s-{uuid4()}"
    with pytest.raises(InvalidInput):
        await sources.upsert(aconn, name=name, connector_type="fake", config=config)
    assert await sources.get_by_name(aconn, name) is None


ALLOWED = [
    {"author": "someone"},
    {"authors": ["a", "b"]},
    {"credential_ref": "github_token"},
    {"nested": {"credential_ref": "a", "base-url": "fake://x", "page.size": 10}},
    {"items": [{"author": "x", "secret_ref": "c"}]},
    {"key": "value"},
    {"cache_key": "x"},
    {"public_key_path": "x"},
]


@pytest.mark.parametrize("config", ALLOWED)
async def test_allowed_keys_pass(aconn: AConn, config: dict[str, Any]) -> None:
    created = await sources.upsert(aconn, name=f"s-{uuid4()}", connector_type="fake", config=config)
    assert created.config == config


@pytest.mark.parametrize(
    ("name", "connector"), [("", "fake"), (" ", "fake"), ("n", ""), ("n", " ")]
)
async def test_blank_names_are_refused(aconn: AConn, name: str, connector: str) -> None:
    with pytest.raises(InvalidInput):
        await sources.upsert(aconn, name=name, connector_type=connector)


async def test_a_source_does_not_show_its_config_in_its_repr(aconn: AConn) -> None:
    created = await sources.upsert(
        aconn, name=f"s-{uuid4()}", connector_type="fake", config={"base": "sentinel-config"}
    )
    assert "sentinel-config" not in repr(created)
    assert created.name not in repr(created)


async def test_get_of_an_unknown_source_is_none(aconn: AConn) -> None:
    assert await sources.get(aconn, uuid4()) is None
    assert await sources.get_by_name(aconn, f"missing-{uuid4()}") is None


async def test_collections_are_idempotent_and_renameable(aconn: AConn, source_id: UUID) -> None:
    first = await sources.upsert_collection(aconn, source_id, "repo-1", "Repo one")
    again = await sources.upsert_collection(aconn, source_id, "repo-1", "Repo one")
    renamed = await sources.upsert_collection(aconn, source_id, "repo-1", "Repo uno")
    assert first == again
    assert (renamed.id, renamed.name) == (first.id, "Repo uno")
    assert (
        await count(aconn, "SELECT count(*) FROM collections WHERE source_id = %s", source_id) == 1
    )


async def test_a_collection_of_an_unknown_source_is_refused(aconn: AConn) -> None:
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        await sources.upsert_collection(aconn, uuid4(), "c", "C")


async def test_a_blank_collection_id_is_refused(aconn: AConn, source_id: UUID) -> None:
    with pytest.raises(InvalidInput):
        await sources.upsert_collection(aconn, source_id, " ", "C")


async def test_disable_switches_off_a_live_source_once_whatever_its_settings_hold(
    aconn: AConn,
) -> None:
    """M13-6 decision 17: a row the writer refuses can be switched off, unchanged otherwise."""
    name = f"src-{uuid4()}"
    source = await sources.upsert(aconn, name=name, connector_type="fake", config={"a": 1})
    await aconn.execute(
        "UPDATE sources SET config = %s, connector_type = 'gone' WHERE id = %s",
        (Jsonb({"password": "synthetic"}), source.id),
    )
    assert await sources.disable(aconn, source.id) is True
    off = await sources.get(aconn, source.id)
    assert off is not None
    assert (off.enabled, off.config) == (False, {"password": "synthetic"})
    assert off.updated_at > source.updated_at
    assert await sources.disable(aconn, source.id) is False
    assert await sources.get(aconn, source.id) == off
    assert await sources.disable(aconn, uuid4()) is False


async def test_disable_every_switches_all_off_and_gives_those_that_were_on(aconn: AConn) -> None:
    """``docs/work/M12-84.md`` decision 3. Each row gets a new time, settings are not looked at, and
    the names come in the order of the ids."""
    async with aconn.transaction(force_rollback=True):
        await aconn.execute("UPDATE sources SET enabled = false")  # those of other tests
        made = [await sources.upsert(aconn, name=f"s-{uuid4()}", connector_type="a") for _ in "123"]
        off = await sources.upsert(aconn, name=f"s-{uuid4()}", connector_type="a", enabled=False)
        gone = await sources.upsert(aconn, name=f"s-{uuid4()}", connector_type="a")
        await remove(aconn, gone.id)
        await aconn.execute(
            "UPDATE sources SET config = '{\"n\": 1e5000}' WHERE id = %s", (made[0].id,)
        )
        await aconn.execute("UPDATE sources SET updated_at = now() - interval '1 day'")
        found = await sources.disable_every(aconn)
        assert found == [
            (each.name, sources.SourceState(each.id, "a", True, None))
            for each in sorted(made, key=lambda each: each.id)
        ]
        cursor = await aconn.execute(
            "SELECT id, enabled, removed_at IS NULL, updated_at = now() FROM sources"
        )
        rows = {row[0]: row[1:] for row in await cursor.fetchall()}
        assert {rows[each.id] for each in (*made, off)} == {(False, True, True)}
        assert rows[gone.id] == (False, False, True)
        assert {row[2] for row in rows.values()} == {True}
        assert await sources.disable_every(aconn) == []


async def test_disable_every_outside_a_transaction_is_an_error(aconn: AConn) -> None:
    with pytest.raises(CatalogError):
        await sources.disable_every(aconn)


async def test_the_id_comes_from_the_exact_name_alone(aconn: AConn) -> None:
    """M13-35 decision 2: also for settings that cannot be read, and for a removed source."""
    name = f"src-{uuid4()}"
    source = await sources.upsert(aconn, name=name, connector_type="fake")
    digits = "7" * 5000
    await aconn.execute(
        "UPDATE sources SET config = %s::jsonb WHERE id = %s", (f'{{"n": {digits}}}', source.id)
    )
    with pytest.raises(ValueError, match="integer string conversion"):  # it really cannot be read
        await sources.get_by_name(aconn, name)
    assert await sources.id_by_name(aconn, name) == source.id
    await remove(aconn, source.id)
    assert await sources.id_by_name(aconn, name) == source.id
    for other in (f"{name} ", f" {name}", name.upper(), name[:-1], ""):
        assert await sources.id_by_name(aconn, other) is None


async def test_disable_leaves_a_removed_source_as_it_is(aconn: AConn) -> None:
    source = await sources.upsert(aconn, name=f"src-{uuid4()}", connector_type="fake")
    await remove(aconn, source.id)
    gone = await sources.get(aconn, source.id)
    assert await sources.disable(aconn, source.id) is False
    assert await sources.get(aconn, source.id) == gone


# --- the mark of settings that nobody has confirmed (docs/work/M13-17.md decision 4) -------------


async def whole(conn: AConn, name: str) -> list[tuple[Any, ...]]:
    cursor = await conn.execute(
        "SELECT s::text, unconfirmed FROM sources AS s WHERE name = %s", (name,)
    )
    return [tuple(row) for row in await cursor.fetchall()]


@pytest.mark.parametrize("unconfirmed", [True, False])
async def test_a_new_source_has_the_mark_that_is_given(aconn: AConn, unconfirmed: bool) -> None:
    name = f"s-{uuid4()}"
    async with aconn.transaction(force_rollback=True):  # no other test finds a marked source
        made = await sources.upsert(
            aconn, name=name, connector_type="fake", unconfirmed=unconfirmed
        )
        assert made.unconfirmed is unconfirmed
        for given in {unconfirmed, False}:  # a row that is there keeps its mark, whatever is given
            found = await sources.upsert(
                aconn, name=name, connector_type="fake", config={"a": 1}, unconfirmed=given
            )
            assert (found.unconfirmed, found.config) == (unconfirmed, {"a": 1})


async def test_settings_of_no_person_never_go_over_confirmed_ones(aconn: AConn) -> None:
    name = f"s-{uuid4()}"
    made = await sources.upsert(aconn, name=name, connector_type="fake", config={"a": 1})
    before = await whole(aconn, name)
    with pytest.raises(SourceConflict, match="a person has confirmed"):
        await sources.upsert(
            aconn, name=name, connector_type="fake", config={"a": 2}, unconfirmed=True
        )
    assert await whole(aconn, name) == before
    async with aconn.transaction():
        await remove(aconn, made.id)
    before = await whole(aconn, name)
    for given in (True, False):
        with pytest.raises(SourceRemoved):
            await sources.upsert(aconn, name=name, connector_type="fake", unconfirmed=given)
    assert await whole(aconn, name) == before


def test_every_caller_says_whether_a_person_adds_the_source() -> None:
    """The keyword has a default for the many tests; a caller that forgets it would let a client's
    settings through as confirmed."""
    without, named = [], 0
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        others = {  # by another name a call would not be found below
            f"{path.relative_to(SRC)}: {each.name} as {each.asname}"
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom | ast.Import)
            for each in node.names
            if (each.name == "upsert" and getattr(node, "module", "").endswith("sources"))
            or (each.name.split(".")[-1] == "sources" and each.asname not in (None, "sources"))
        }
        assert not others
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not ast.unparse(node.func).endswith(
                "sources.upsert"
            ):
                continue
            if "unconfirmed" in {each.arg for each in node.keywords}:
                named += 1
            else:
                without.append(f"{path.relative_to(SRC)}:{node.lineno}")
    assert without == []
    assert named >= 2
