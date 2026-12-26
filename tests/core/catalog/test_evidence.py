"""``evidence.record`` (criterion 6): one transaction, timezone-aware past ``read_at``, no content
in errors, and a stale read never replaces a newer one."""

from __future__ import annotations

import asyncio
import re
import traceback
import unicodedata
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core.catalog import assets, evidence, evidence_values, sources
from brain.core.catalog.assets import Change
from brain.core.catalog.errors import CatalogError, InvalidInput, UnknownAsset
from brain.core.catalog.revisions import RevisionInput
from brain.core.principals import InvalidPrincipal
from tests.core.catalog.conftest import AConn
from tests.core.catalog.helpers import past, sha

pytestmark = pytest.mark.anyio
SENTINEL = "fake:group/sentinel-principal-7f3a"


async def rows(conn: AConn, query: str, *params: Any) -> list[tuple[Any, ...]]:
    cursor = await conn.execute(query.encode(), params)
    return await cursor.fetchall()


async def evidence_rows(conn: AConn, asset_id: UUID) -> list[tuple[Any, ...]]:
    return await rows(
        conn,
        "SELECT status, principals, read_at FROM permission_evidence WHERE asset_id = %s "
        "ORDER BY read_at, recorded_at",
        asset_id,
    )


@pytest.fixture
async def asset_id(aconn: AConn, source_id: UUID) -> UUID:
    result = await assets.apply_change(
        aconn,
        Change(
            source_id,
            "doc-1",
            "added",
            "c1",
            path="docs/a.md",
            revision=RevisionInput("rev-1", content_hash=sha("rev-1")),
        ),
    )
    assert result.asset_id is not None
    return result.asset_id


async def test_record_inserts_a_row_and_moves_the_pointer(aconn: AConn, asset_id: UUID) -> None:
    when = past()
    recorded = await evidence.record(
        aconn, asset_id, "known", ["github:team/x", "public", "fs:gid/1000"], when
    )
    assert recorded.is_current is True
    assert await evidence_rows(aconn, asset_id) == [
        ("known", ["github:team/x", "public", "fs:gid/1000"], when)
    ]
    assert await assets.current_evidence_id(aconn, asset_id) == recorded.id


# --- the text it was recorded for (docs/work/M10-17.md decision 3) ---------------------------


async def names(conn: AConn, evidence_id: UUID) -> str | None:
    """The revision that the row names."""
    ((name,),) = await rows(
        conn,
        "SELECT r.source_revision FROM permission_evidence e LEFT JOIN asset_revisions r "
        "ON r.id = e.revision_id WHERE e.id = %s",
        evidence_id,
    )
    assert name is None or isinstance(name, str)
    return name


async def report(conn: AConn, asset_id: UUID, kind: str, revision: RevisionInput | None) -> None:
    """A change of the item with the next revision, which becomes the current one."""
    ((source, external_id),) = await rows(
        conn, "SELECT source_id, external_id FROM assets WHERE id = %s", asset_id
    )
    key = uuid4().hex
    await assets.apply_change(
        conn, Change(source, external_id, kind, key, path="docs/a.md", revision=revision)
    )


async def test_a_row_names_the_fetched_current_revision(aconn: AConn, asset_id: UUID) -> None:
    first = await evidence.record(aconn, asset_id, "known", ["public"], past(9))
    unread = await evidence.record_unreadable(aconn, asset_id, "error", past(8))
    await report(aconn, asset_id, "changed", RevisionInput("rev-2", content_hash=sha("rev-2")))
    second = await evidence.record(aconn, asset_id, "known", ["public"], past(7))
    found = [await names(aconn, row.id) for row in (first, unread, second)]
    assert found == ["rev-1", "rev-1", "rev-2"]


@pytest.mark.parametrize("status", ["failed", "denied", "skipped", None])
async def test_a_row_names_no_revision_without_content(
    aconn: AConn, source_id: UUID, status: str | None
) -> None:
    """Nor later, when that revision is fetched after all: the row says what was so at its time.
    Mutation: a revision without content is named."""
    observed = status and RevisionInput("rev-1", crawl_status=status, reason=status)
    added = Change(source_id, "doc-2", "added", "c1", path="docs/b.md", revision=observed or None)
    asset = (await assets.apply_change(aconn, added)).asset_id
    assert asset is not None
    before = await evidence.record(aconn, asset, "known", ["public"], past(9))
    assert before.is_current
    assert await names(aconn, before.id) is None
    await report(aconn, asset, "changed", RevisionInput("rev-1", content_hash=sha("rev-1")))
    after = await evidence.record(aconn, asset, "known", ["public"], past(8))
    assert [await names(aconn, row.id) for row in (before, after)] == [None, "rev-1"]


async def test_a_late_row_names_no_revision(aconn: AConn, asset_id: UUID) -> None:
    """Mutation: it does."""
    when = past()
    await evidence.record(aconn, asset_id, "known", ["public"], when)
    late = await evidence.record(aconn, asset_id, "known", ["public"], when - timedelta(seconds=1))
    same = await evidence.record(aconn, asset_id, "known", ["public"], when)
    assert (late.is_current, await names(aconn, late.id)) == (False, None)
    assert (same.is_current, await names(aconn, same.id)) == (True, "rev-1")


async def test_a_row_of_a_deleted_item_names_no_revision(aconn: AConn, asset_id: UUID) -> None:
    """Its text may be gone from the source, and the purge goes by it. Mutation: it is named."""
    await report(aconn, asset_id, "deleted", None)
    assert await rows(
        aconn,
        "SELECT 1 FROM assets a JOIN asset_revisions r ON r.id = a.current_revision_id "
        "WHERE a.id = %s AND a.deleted_at IS NOT NULL AND r.crawl_status = 'fetched'",
        asset_id,
    )
    row = await evidence.record(aconn, asset_id, "known", ["public"], past())
    assert (row.is_current, await names(aconn, row.id)) == (True, None)


@pytest.mark.parametrize("status", ["unknown", "error"])
async def test_unknown_and_error_evidence_is_stored_without_principals(
    aconn: AConn, asset_id: UUID, status: str
) -> None:
    recorded = await evidence.record(aconn, asset_id, status, [], past())
    assert await assets.current_evidence_id(aconn, asset_id) == recorded.id
    assert [(r[0], r[1]) for r in await evidence_rows(aconn, asset_id)] == [(status, [])]


async def test_known_with_no_principals_is_stored_as_is(aconn: AConn, asset_id: UUID) -> None:
    await evidence.record(aconn, asset_id, "known", [], past())
    assert [(r[0], r[1]) for r in await evidence_rows(aconn, asset_id)] == [("known", [])]


@pytest.mark.parametrize("status", ["unknown", "error"])
async def test_principals_are_refused_unless_the_status_is_known(
    aconn: AConn, asset_id: UUID, status: str
) -> None:
    with pytest.raises(InvalidInput) as info:
        await evidence.record(aconn, asset_id, status, [SENTINEL], past())
    assert SENTINEL not in str(info.value)
    assert await evidence_rows(aconn, asset_id) == []
    assert await assets.current_evidence_id(aconn, asset_id) is None


async def test_an_unknown_status_is_refused(aconn: AConn, asset_id: UUID) -> None:
    with pytest.raises(InvalidInput):
        await evidence.record(aconn, asset_id, "granted", [], past())
    assert await evidence_rows(aconn, asset_id) == []


# --- read_at ---------------------------------------------------------------------------------


async def test_a_naive_read_at_is_refused(aconn: AConn, asset_id: UUID) -> None:
    with pytest.raises(InvalidInput):
        await evidence.record(aconn, asset_id, "known", ["public"], datetime(2026, 1, 1, 12, 0))
    assert await evidence_rows(aconn, asset_id) == []
    assert await assets.current_evidence_id(aconn, asset_id) is None


@pytest.mark.parametrize("ahead", [timedelta(seconds=30), timedelta(days=1)])
async def test_a_future_read_at_is_refused(aconn: AConn, asset_id: UUID, ahead: timedelta) -> None:
    with pytest.raises(InvalidInput):
        await evidence.record(aconn, asset_id, "known", ["public"], datetime.now(UTC) + ahead)
    assert await evidence_rows(aconn, asset_id) == []


async def test_a_future_read_at_in_another_zone_is_refused(aconn: AConn, asset_id: UUID) -> None:
    far_east = timezone(timedelta(hours=14))
    with pytest.raises(InvalidInput):
        await evidence.record(
            aconn, asset_id, "known", ["public"], datetime.now(far_east) + timedelta(minutes=5)
        )


class SneakyTime(datetime):
    """Claims to be in the past whatever it holds."""

    def __gt__(self, other: object) -> bool:
        return False


async def test_a_datetime_subclass_is_refused(aconn: AConn, asset_id: UUID) -> None:
    """Security 1: a subclass could pass a far-future read as current and block revocations."""
    with pytest.raises(InvalidInput):
        await evidence.record(
            aconn, asset_id, "known", ["public"], SneakyTime(2999, 1, 1, tzinfo=UTC)
        )
    assert await evidence_rows(aconn, asset_id) == []


async def test_an_aware_read_at_in_another_zone_is_stored_as_the_same_instant(
    aconn: AConn, asset_id: UUID
) -> None:
    plus_five = timezone(timedelta(hours=5))
    when = (datetime.now(UTC) - timedelta(hours=1)).astimezone(plus_five)
    await evidence.record(aconn, asset_id, "known", ["public"], when)
    [(_, _, stored)] = await evidence_rows(aconn, asset_id)
    assert stored == when
    assert stored.tzinfo is not None


# --- principals ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    ["", " ", "\t", "\n", " leading", "trailing ", "a\nb", "a\x00b", "a\x7fb", "\u00a0"],
)
async def test_empty_whitespace_and_unnormalised_principals_are_refused(
    aconn: AConn, asset_id: UUID, bad: str
) -> None:
    with pytest.raises(InvalidInput) as info:
        await evidence.record(aconn, asset_id, "known", [SENTINEL, bad], past())
    assert SENTINEL not in str(info.value) + repr(info.value)
    assert await evidence_rows(aconn, asset_id) == []
    assert await assets.current_evidence_id(aconn, asset_id) is None


@pytest.mark.parametrize("bad", [42, None, b"public", ["public"]])
async def test_a_principal_that_is_not_a_string_is_refused(
    aconn: AConn, asset_id: UUID, bad: Any
) -> None:
    with pytest.raises(InvalidInput):
        await evidence.record(aconn, asset_id, "known", [bad], past())
    assert await evidence_rows(aconn, asset_id) == []


async def test_a_bare_string_is_not_a_list_of_principals(aconn: AConn, asset_id: UUID) -> None:
    with pytest.raises(InvalidInput):
        await evidence.record(aconn, asset_id, "known", "public", past())
    assert await evidence_rows(aconn, asset_id) == []


async def test_principals_are_stored_exactly_as_given(aconn: AConn, asset_id: UUID) -> None:
    given = ["zeta:grp/Z", "alpha:grp/A", "alpha:grp/A", "confluence:group/Team-1"]
    await evidence.record(aconn, asset_id, "known", given, past())
    [(_, stored, _)] = await evidence_rows(aconn, asset_id)
    assert stored == given


# --- M02-2: the principal grammar at write (criterion 6, amendments 1 and 2) ---------------------

PRINCIPAL_ATTACKS = [
    "user:id/x ",
    "PUBLIC",
    "github:team/x,public",
    " public",
    "public\n",
    "\u0440ublic",
    "github:team/",
    ":team/x",
    unicodedata.normalize("NFD", "fake:user/\u00e5sa"),
    "x" * 10_000,
    "github:team/a\u200bb",
    "github:team/a\x85b",
    "github:team/a\u2028b",
    "github:team/a\ud800b",
    "\ud800",
    "confluence:group/Team 1",
]


@pytest.mark.parametrize("bad", PRINCIPAL_ATTACKS)
async def test_principals_outside_the_grammar_are_refused_and_nothing_is_written(
    aconn: AConn, asset_id: UUID, bad: str
) -> None:
    with pytest.raises(InvalidInput) as info:
        await evidence.record(aconn, asset_id, "known", [SENTINEL, bad], past())
    rendered = "".join(traceback.format_exception(info.value))
    assert SENTINEL not in rendered
    assert bad.strip() == "" or bad not in rendered
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__
    assert await evidence_rows(aconn, asset_id) == []
    assert await assets.current_evidence_id(aconn, asset_id) is None


def test_a_lone_surrogate_is_invalid_input_never_a_unicode_error() -> None:
    with pytest.raises(InvalidInput):
        evidence.validated_principals(["fake:group/\udfff"])


@pytest.mark.parametrize("reserved", ["service:indexer/x", "user:id/x"])
async def test_principals_in_platform_namespaces_are_refused(
    aconn: AConn, asset_id: UUID, reserved: str
) -> None:
    with pytest.raises(InvalidInput):
        await evidence.record(aconn, asset_id, "known", [reserved], past())
    assert await evidence_rows(aconn, asset_id) == []


def test_valid_principals_pass_the_hook_unchanged() -> None:
    given = ["public", "github:team/x", "fs:gid/1000", "fake:user/\u00e5sa"]
    assert evidence.validated_principals(given) == given


def test_the_hook_uses_parse_principal(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []

    def parse(value: object) -> object:
        seen.append(value)
        raise InvalidPrincipal("refused")

    monkeypatch.setattr(evidence_values, "parse_principal", parse)
    with pytest.raises(InvalidInput):
        evidence.validated_principals(["public"])
    assert seen == ["public"]


async def test_the_principal_rules_have_one_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    """M02-2 replaces ``validated_principals`` only; ``record`` calls it for every write."""
    seen: list[Sequence[str]] = []

    def hook(principals: Sequence[str]) -> list[str]:
        seen.append(principals)
        raise InvalidInput("hook ran")

    monkeypatch.setattr(evidence, "validated_principals", hook)
    with pytest.raises(InvalidInput, match="hook ran"):
        await evidence.record(None, uuid4(), "known", ["public"], past())  # type: ignore[arg-type]
    assert seen == [["public"]]


# --- one transaction -------------------------------------------------------------------------


async def test_the_row_and_the_pointer_change_together(own_database_url: str) -> None:
    """A failure while moving the pointer leaves no evidence row behind."""
    async with await psycopg.AsyncConnection.connect(own_database_url, autocommit=True) as conn:
        created = await sources.upsert(conn, name="s", connector_type="fake")
        result = await assets.apply_change(
            conn, Change(created.id, "doc-1", "added", "c1", path="docs/a.md")
        )
        assert result.asset_id is not None
        await conn.execute(
            b"""
            CREATE FUNCTION refuse_pointer() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.current_evidence_id IS NOT NULL THEN
                    RAISE EXCEPTION 'pointer refused';
                END IF;
                RETURN NEW;
            END $$;
            CREATE TRIGGER refuse_pointer BEFORE UPDATE ON assets
                FOR EACH ROW EXECUTE FUNCTION refuse_pointer();
            """
        )
        with pytest.raises(psycopg.errors.RaiseException):
            await evidence.record(conn, result.asset_id, "known", [SENTINEL], past())
        assert await rows(conn, "SELECT count(*) FROM permission_evidence") == [(0,)]
        assert await assets.current_evidence_id(conn, result.asset_id) is None


async def test_a_database_rejection_names_no_row_or_principal(
    aconn: AConn, asset_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If a value passes the Python rules but the schema refuses it, the driver text (which echoes
    the failing row) must not reach the caller."""
    monkeypatch.setattr(evidence, "validated_principals", lambda p: [SENTINEL, *p])
    with pytest.raises(CatalogError) as info:
        await evidence.record(aconn, asset_id, "known", [""], past())  # '' trips the table CHECK
    rendered = "".join(traceback.format_exception(info.value))
    assert SENTINEL not in rendered
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__ is True
    assert await evidence_rows(aconn, asset_id) == []


async def test_a_record_inside_the_callers_transaction_rolls_back_with_it(
    aconn: AConn, asset_id: UUID
) -> None:
    async def work() -> None:
        async with aconn.transaction():
            await evidence.record(aconn, asset_id, "known", ["public"], past())
            raise RuntimeError("caller fails after recording")

    with pytest.raises(RuntimeError):
        await work()
    assert await evidence_rows(aconn, asset_id) == []
    assert await assets.current_evidence_id(aconn, asset_id) is None


async def test_an_unknown_asset_is_refused_and_nothing_is_written(aconn: AConn) -> None:
    with pytest.raises(UnknownAsset):
        await evidence.record(aconn, uuid4(), "known", ["public"], past())
    with pytest.raises(UnknownAsset):
        await assets.current_evidence_id(aconn, uuid4())


# --- ordering: a stale read never replaces a newer one ---------------------------------------


async def test_a_newer_read_replaces_the_current_evidence(aconn: AConn, asset_id: UUID) -> None:
    older = await evidence.record(aconn, asset_id, "known", ["public"], past(60))
    newer = await evidence.record(aconn, asset_id, "known", ["team:group/a"], past(10))
    assert (older.is_current, newer.is_current) == (True, True)
    assert await assets.current_evidence_id(aconn, asset_id) == newer.id
    assert len(await evidence_rows(aconn, asset_id)) == 2


async def test_a_stale_report_is_stored_but_does_not_undo_a_newer_revocation(
    aconn: AConn, asset_id: UUID
) -> None:
    await evidence.record(aconn, asset_id, "known", ["team:group/a"], past(60))
    revoked = await evidence.record(aconn, asset_id, "known", [], past(10))
    stale = await evidence.record(aconn, asset_id, "known", ["team:group/a"], past(30))
    assert stale.is_current is False
    assert await assets.current_evidence_id(aconn, asset_id) == revoked.id
    assert len(await evidence_rows(aconn, asset_id)) == 3


async def test_a_read_at_the_same_instant_replaces_the_current_evidence(
    aconn: AConn, asset_id: UUID
) -> None:
    when = past(10)
    await evidence.record(aconn, asset_id, "known", ["public"], when)
    second = await evidence.record(aconn, asset_id, "error", [], when)
    assert second.is_current is True
    assert await assets.current_evidence_id(aconn, asset_id) == second.id


async def test_concurrent_records_leave_the_newest_read_current(
    aconn: AConn, asset_id: UUID, connect: Callable[[], Awaitable[AConn]]
) -> None:
    connections = [await connect() for _ in range(8)]
    reads = [past(100 - 10 * n) for n in range(8)]  # increasing; the last is the newest
    results = await asyncio.gather(
        *(
            evidence.record(c, asset_id, "known", [f"team:group/{n}"], when)
            for n, (c, when) in enumerate(zip(connections, reads, strict=True))
        )
    )
    assert len(await evidence_rows(aconn, asset_id)) == 8
    newest = results[-1]
    assert await assets.current_evidence_id(aconn, asset_id) == newest.id
    assert await rows(
        aconn,
        "SELECT e.principals FROM assets a JOIN permission_evidence e "
        "ON e.id = a.current_evidence_id WHERE a.id = %s",
        asset_id,
    ) == [(["team:group/7"],)]


# --- evidence on deleted assets and on revisions ---------------------------------------------


async def test_evidence_can_be_recorded_for_a_deleted_asset(
    aconn: AConn, source_id: UUID, asset_id: UUID
) -> None:
    await assets.apply_change(aconn, Change(source_id, "doc-1", "deleted", "d1"))
    recorded = await evidence.record(aconn, asset_id, "known", [], past())
    assert await assets.current_evidence_id(aconn, asset_id) == recorded.id


async def test_a_revision_remembers_the_evidence_in_force_when_it_was_recorded(
    aconn: AConn, source_id: UUID, asset_id: UUID
) -> None:
    first = await assets.apply_change(
        aconn, Change(source_id, "doc-1", "changed", "c0", path="docs/a.md")
    )
    recorded = await evidence.record(aconn, asset_id, "known", ["public"], past())
    later = await assets.apply_change(
        aconn,
        Change(
            source_id,
            "doc-1",
            "changed",
            "c2",
            revision=RevisionInput("rev-2", content_hash=sha("rev-2")),
        ),
    )
    stored = await rows(
        aconn,
        "SELECT source_revision, evidence_id FROM asset_revisions WHERE asset_id = %s "
        "ORDER BY source_revision",
        asset_id,
    )
    assert stored == [("rev-1", None), ("rev-2", recorded.id)]
    assert first.applied
    assert later.applied


# --- ADR 0003: nothing in brain.core decides who may see content -----------------------------

CATALOG = Path(__file__).resolve().parents[3] / "src" / "brain" / "core" / "catalog"


def test_the_evidence_table_is_named_only_in_evidence_py() -> None:
    named = {p.name for p in CATALOG.glob("*.py") if "permission_evidence" in p.read_text()}
    assert named == {"evidence.py"}


def test_no_catalog_function_decides_visibility() -> None:
    pattern = re.compile(r"def\s+\w*(can_|may_|is_visible|is_allowed|has_access|visible|allow)\w*")
    for path in CATALOG.glob("*.py"):
        assert pattern.search(path.read_text()) is None, path.name


def test_the_evidence_docstring_states_that_unknown_means_no_access() -> None:
    doc = evidence.__doc__ or ""
    assert "no access" in doc
    assert "D5" in doc
