"""The catalog's second line for connector text (``docs/work/M02-15.md`` criterion 7).

Each input check (``assets.Change``, ``failures.record_failed``, ``sources.upsert_collection``,
``RevisionInput``) refuses NUL, a lone surrogate and one byte over the field's bound with
``InvalidInput`` (a per-item ``CatalogError``, never a ``DataError`` or ``UnicodeEncodeError``),
and a value at the bound made of 4-byte characters is stored, its ``gone:`` key too. Real
PostgreSQL; synthetic values only.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core import text_policy
from brain.core.catalog import assets, failures, sources
from brain.core.catalog.errors import InvalidInput
from brain.core.catalog.revisions import RevisionInput

pytestmark = pytest.mark.anyio

AConn = psycopg.AsyncConnection[Any]
FOUR = "\U0001f600"  # a 4-byte character


def bad_values(bound: int) -> list[Any]:
    return [
        pytest.param("a\x00b", id="nul"),
        pytest.param("a" + chr(0xD800), id="surrogate"),
        pytest.param("a" * (bound + 1), id="over"),
    ]


def at_bound(bound: int) -> str:
    value = FOUR * (bound // 4)
    assert len(value.encode("utf-8")) == bound
    return value


CHANGE_FIELDS = {
    "external_id": text_policy.MAX_KEY_BYTES,
    "change_key": text_policy.MAX_STORED_KEY_BYTES,
    "path": text_policy.MAX_PATH_BYTES,
    "title": text_policy.MAX_TITLE_BYTES,
    "canonical_url": text_policy.MAX_URL_BYTES,
    "source_revision": text_policy.MAX_KEY_BYTES,
}


def change_args(field: str, value: str) -> dict[str, Any]:
    args: dict[str, Any] = {
        "external_id": "a",
        "kind": "added",
        "change_key": "k",
        "path": "a.txt",
        "title": "t",
        "canonical_url": "https://example.invalid/a",
        "source_revision": None,
    }
    args[field] = value
    return args


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param(field, bad.values[0], id=f"{field}-{bad.id}")
        for field, bound in CHANGE_FIELDS.items()
        for bad in bad_values(bound)
    ],
)
async def test_an_asset_change_refuses_bad_text(
    aconn: AConn, source_id: UUID, field: str, value: str
) -> None:
    with pytest.raises(InvalidInput) as info:
        await assets.apply_change(aconn, assets.Change(source_id, **change_args(field, value)))
    assert value not in str(info.value)


FAILURE_FIELDS = {
    "external_id": text_policy.MAX_KEY_BYTES,
    "change_key": text_policy.MAX_STORED_KEY_BYTES,
    "path": text_policy.MAX_PATH_BYTES,
    "title": text_policy.MAX_TITLE_BYTES,
    "source_revision": text_policy.MAX_KEY_BYTES,
}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param(field, bad.values[0], id=f"{field}-{bad.id}")
        for field, bound in FAILURE_FIELDS.items()
        for bad in bad_values(bound)
    ],
)
async def test_a_failure_record_refuses_bad_text(
    aconn: AConn, source_id: UUID, field: str, value: str
) -> None:
    args: dict[str, Any] = {"external_id": "a", "change_key": "k", "path": "a.txt", "title": "t"}
    args["source_revision"] = None
    args[field] = value
    external_id, change_key = args.pop("external_id"), args.pop("change_key")
    with pytest.raises(InvalidInput):
        await failures.record_failed(
            aconn, source_id, external_id, change_key, reason="contract_violation", **args
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        *[
            pytest.param("external_id", bad.values[0], id=f"external_id-{bad.id}")
            for bad in bad_values(text_policy.MAX_KEY_BYTES)
        ],
        *[
            pytest.param("name", bad.values[0], id=f"name-{bad.id}")
            for bad in bad_values(text_policy.MAX_TITLE_BYTES)
        ],
    ],
)
async def test_a_collection_refuses_bad_text(
    aconn: AConn, source_id: UUID, field: str, value: str
) -> None:
    args = {"external_id": "c1", "name": "Docs"} | {field: value}
    with pytest.raises(InvalidInput):
        await sources.upsert_collection(aconn, source_id, args["external_id"], args["name"])


@pytest.mark.parametrize(
    ("field", "value"),
    [
        *[
            pytest.param("source_revision", bad.values[0], id=f"source_revision-{bad.id}")
            for bad in bad_values(text_policy.MAX_KEY_BYTES)
        ],
        *[
            pytest.param("owner", bad.values[0], id=f"owner-{bad.id}")
            for bad in bad_values(text_policy.MAX_OWNER_BYTES)
        ],
        *[
            pytest.param("canonical_url", bad.values[0], id=f"canonical_url-{bad.id}")
            for bad in bad_values(text_policy.MAX_URL_BYTES)
        ],
        *[
            pytest.param("reason", bad.values[0], id=f"reason-{bad.id}")
            for bad in bad_values(text_policy.MAX_REASON_BYTES)
        ],
    ],
)
def test_a_revision_input_refuses_bad_text(field: str, value: str) -> None:
    args: dict[str, Any] = {"source_revision": "r1", "reason": "x"} | {field: value}
    with pytest.raises(InvalidInput):
        RevisionInput(crawl_status="failed", **args)


async def test_values_at_the_bound_in_four_byte_characters_are_stored(
    aconn: AConn, source_id: UUID
) -> None:
    external_id = at_bound(text_policy.MAX_KEY_BYTES)
    key = at_bound(text_policy.MAX_KEY_BYTES)
    revision = at_bound(text_policy.MAX_KEY_BYTES)
    added = await assets.apply_change(
        aconn,
        assets.Change(
            source_id,
            external_id,
            "added",
            key,
            path=at_bound(text_policy.MAX_PATH_BYTES)[:4096],
            title=at_bound(text_policy.MAX_TITLE_BYTES),
            revision=RevisionInput(
                revision,
                "failed",
                reason="contract_violation",
                owner=at_bound(text_policy.MAX_OWNER_BYTES),
            ),
        ),
    )
    assert added.applied
    gone = await assets.apply_change(
        aconn, assets.Change(source_id, external_id, "deleted", f"gone:{key}")
    )
    assert gone.applied
    collection = await sources.upsert_collection(
        aconn, source_id, at_bound(text_policy.MAX_KEY_BYTES), at_bound(text_policy.MAX_TITLE_BYTES)
    )
    assert collection.external_id == at_bound(text_policy.MAX_KEY_BYTES)
    cursor = await aconn.execute(
        "SELECT change_key FROM asset_changes c JOIN assets a ON a.id = c.asset_id "
        "WHERE a.source_id = %s ORDER BY c.seq",
        (source_id,),
    )
    assert [row[0] for row in await cursor.fetchall()] == [key, f"gone:{key}"]
    failed = await failures.record_failed(
        aconn,
        source_id,
        at_bound(text_policy.MAX_KEY_BYTES)[:-1] + "a" * 4,
        f"refused:{'0' * 64}",
        path="b.txt",
        reason="contract_violation",
        title=at_bound(text_policy.MAX_TITLE_BYTES),
        source_revision=revision,
    )
    assert failed.logged
