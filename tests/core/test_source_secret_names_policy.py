"""``brain.core.source_secret_names_policy`` (M13-2 criterion 1; decisions 1 and 2). Pure, except
the last test: a built name is stored by ``sources.upsert`` on real PostgreSQL."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core.catalog import sources
from brain.core.connector_source import referenced_secrets
from brain.core.secret_names_policy import is_secret_name
from brain.core.source_secret_names_policy import (
    belongs_to,
    field_of,
    is_field,
    is_foreign,
    is_reserved,
    is_temporary_of,
    source_secret_name,
    temporary_name,
)
from tests.core.source_secret_support import SOURCE_A, SOURCE_B

HEX = SOURCE_A.hex
GOOD_FIELDS = ["a", "token", "api_token_2", "z9_", "a" * 64]
BAD_FIELDS = [
    "",
    "Token",
    "tOken",
    "1token",
    "_token",
    "to.ken",
    "to-ken",
    "to/ken",
    "token\n",
    "\ntoken",
    "to ken",
    "tokén",
    "t\u0661",  # an Arabic-Indic digit
    "a" * 65,
]


@pytest.mark.parametrize("field", GOOD_FIELDS)
def test_a_built_name_is_a_secret_name_of_its_source(field: str) -> None:
    name = source_secret_name(SOURCE_A, field)
    assert name == f"ui.{HEX}.{field}"
    assert is_field(field)
    assert is_secret_name(name)
    assert is_reserved(name)
    assert belongs_to(name, SOURCE_A)
    assert field_of(name, SOURCE_A) == field
    assert not is_foreign(name, SOURCE_A)
    assert not belongs_to(name, SOURCE_B)
    assert is_foreign(name, SOURCE_B)


def test_two_ids_or_two_fields_never_give_one_name() -> None:
    ids = [SOURCE_A, SOURCE_B, *(uuid4() for _ in range(20))]
    names = {source_secret_name(source_id, field) for source_id in ids for field in GOOD_FIELDS}
    assert len(names) == len(ids) * len(GOOD_FIELDS)


@pytest.mark.parametrize("field", BAD_FIELDS)
def test_a_wrong_field_is_refused_without_repeating_it(field: str) -> None:
    assert not is_field(field)
    with pytest.raises(ValueError, match=r"^the field of a source credential is not valid$"):
        source_secret_name(SOURCE_A, field)
    assert field_of(f"ui.{HEX}.{field}", SOURCE_A) is None


@pytest.mark.parametrize("field", [None, 1, b"token"])
def test_a_field_that_is_no_text_is_refused(field: Any) -> None:
    assert not is_field(field)
    with pytest.raises(ValueError, match="not valid"):
        source_secret_name(SOURCE_A, field)


@pytest.mark.parametrize("source_id", [None, HEX, str(SOURCE_A), 1])
def test_a_source_id_that_is_no_uuid_owns_nothing(source_id: Any) -> None:
    with pytest.raises(ValueError, match="must be a UUID"):
        source_secret_name(source_id, "token")
    assert not belongs_to(f"ui.{HEX}.token", source_id)
    assert is_foreign(f"ui.{HEX}.token", source_id)


@pytest.mark.parametrize(
    "name",
    [
        "ui.",
        "ui.x",
        f"ui.{HEX}",
        f"ui.{HEX}.",
        f"ui.{HEX.upper()}.token",
        f"ui.{SOURCE_A}.token",  # with dashes
        f"ui.{HEX[:31]}.token",
        f"ui.{HEX}0.token",
        f"ui.{HEX}.to.ken",
        f"ui.{HEX}.token\n",
        f"ui.{HEX}..token",
    ],
)
def test_a_malformed_reserved_name_belongs_to_nobody(name: str) -> None:
    assert is_reserved(name)
    assert not belongs_to(name, SOURCE_A)
    assert is_foreign(name, SOURCE_A)


@pytest.mark.parametrize("name", ["token", "ui", "ui_token", "xui.token", "UI.x", ".ui.x", None])
def test_every_other_name_is_ordinary(name: Any) -> None:
    assert not is_reserved(name)
    assert not is_foreign(name, SOURCE_A)
    assert not belongs_to(name, SOURCE_A)


def test_a_temporary_name_is_no_secret_name_and_holds_its_source() -> None:
    name = temporary_name(SOURCE_A, "0" * 32)
    assert name.startswith(".")
    assert HEX in name
    assert not is_secret_name(name)
    assert not is_reserved(name)
    assert is_temporary_of(name, SOURCE_A)
    assert not is_temporary_of(name, SOURCE_B)
    for other in (name + "x", name[1:], f".ui.{HEX}.tmp", f".ui.{HEX}.{'0' * 31}.tmp"):
        assert not is_temporary_of(other, SOURCE_A)
    with pytest.raises(ValueError, match="32 hex digits"):
        temporary_name(SOURCE_A, "../x")


@pytest.fixture
async def aconn(migrated_database_url: str) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
    async with await psycopg.AsyncConnection.connect(migrated_database_url) as conn:
        yield conn
        await conn.rollback()


@pytest.mark.anyio
async def test_a_configuration_may_name_it_and_the_binding_table_takes_it(
    aconn: psycopg.AsyncConnection[Any],
) -> None:
    name = source_secret_name(UUID(int=2**128 - 1), "a" * 64)  # the longest there is
    row = await sources.upsert(
        aconn, name=f"names-{uuid4()}", connector_type="fake", config={"credential_ref": name}
    )
    assert referenced_secrets(row.config) == {name}
    await aconn.execute(
        "INSERT INTO source_secret_bindings (source_id, config_digest, secret_names) "
        "VALUES (%s, %s, %s)",
        (row.id, "0" * 64, [name]),
    )
