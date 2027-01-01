"""``python -m brain.operations.gaps``: its numbers on a catalog the real sync and extract job
built (M12-3 criteria 1 to 5 and 9). Synthetic data only; real PostgreSQL."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from brain.core.catalog import source_overview
from brain.extraction.document_policy import FAILURE_REASONS, GUARD_REASONS
from brain.operations import gap_reads
from brain.permissions import collection_states, views
from brain.permissions.permission_policy import Freshness
from tests.core.engine_support import make_rig
from tests.extraction.job_support import Adapter, document
from tests.operations.gap_support import (
    AConn,
    Item,
    add,
    collection,
    collection_id,
    counted,
    expected,
    extract,
    index,
    items,
    missing,
    name_of,
    report,
    run,
    seed,
)
from tests.permissions.support import scope, service, user
from tests.worker.support import restored_logging

pytestmark = pytest.mark.anyio

INDEX_REASONS = (
    "unavailable",
    "timeout",
    "rate_limited",
    "unauthorised",
    "rejected",
    "invalid_response",
    "adapter_error",
    "too_many_chunks",
)
NAMES = {"A": "First", "B": "Second", "C": "Third"}


@pytest.fixture(autouse=True)
def _logging() -> Iterator[None]:
    with restored_logging():
        yield


async def test_exact_counts(db_url: str, capsys: pytest.CaptureFixture[str]) -> None:
    one = [
        *items("A", discovered=1, indexed=2, stale=3, denied=4, skipped=5, failed=6),
        *items("B", indexed=3, failed=1),
        *items("C", denied=2),
        *items(None, indexed=1),
    ]
    two = [*items("A", indexed=1), *items("B", skipped=2, stale=1), *items("C", discovered=2)]
    async with make_rig(db_url) as first, make_rig(db_url) as second:
        await seed(first, one, NAMES)
        await seed(second, two, NAMES)
        add(first, "gone", "A")
        add(first, "lost-state", "A")
        await first.sync()
        first.backend.delete("gone")
        first.backend.log_removed("never-seen", "docs/never-seen.txt")  # a tombstone
        await first.sync()
        await first.rows(
            "DELETE FROM coverage_items WHERE asset_id = (SELECT id FROM assets "
            "WHERE source_id = %s AND external_id = 'lost-state')",
            first.source_id,
        )
        dead = await first.one(
            "SELECT count(*) FROM assets WHERE source_id = %s AND deleted_at IS NOT NULL",
            first.source_id,
        )
        assert dead == 2  # the deleted item and the tombstone are in the catalog
        found = await report(capsys, db_url)
        names = [await name_of(first), await name_of(second)]
    assert list(found) == sorted(names)

    wanted = expected(one)
    wanted["A"]["total"] += 1  # the item without a state: in no state, but in the total
    assert counted(found[names[0]]) == wanted
    assert counted(found[names[1]]) == expected(two)
    without = {
        (name, each["external_id"]): each["without_state"]
        for name in names
        for each in found[name]["collections"]
    }
    assert without.pop((names[0], "A")) == 1
    assert set(without.values()) == {0}
    assert {each["name"] for each in found[names[1]]["collections"]} == set(NAMES.values())
    assert collection(found[names[0]], None)["name"] is None


async def test_items_nobody_may_see_are_counted(
    db_url: str, aconn: AConn, capsys: pytest.CaptureFixture[str]
) -> None:
    wanted = [*items("A", indexed=2, denied=3, failed=4), *items("B", denied=1)]
    async with make_rig(db_url) as rig:
        # A failed fetch leaves an item visible when its permissions were read: here they were not.
        rig.backend.unknown.update(item.ext for item in wanted if item.state == "failed")
        await seed(rig, wanted, NAMES)
        found = (await report(capsys, db_url))[await name_of(rig)]
        assert counted(found) == expected(wanted)
        subjects = [
            user("alice", rig.principal("g")),
            user("bob", rig.principal("other")),
            user("carol"),
            service("indexer", rig.principal("g")),
        ]
        seen = []
        for subject in subjects:
            seen += await views.visible_counts(
                aconn,
                subject,
                scope(rig.source_id, principals=subject),
                rig.source_id,
                freshness=Freshness(30 * 86_400),
            )
    assert sum(each.indexed for each in seen) == 4  # the control: two subjects see the two items
    assert {(each.denied, each.failed) for each in seen} == {(0, 0)}


async def test_reasons_are_codes_and_nothing_else(
    db_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    hostile = [
        "a reason with spaces",
        "rule:detail",
        "bell\x07",
        "bidi\u202e",
        "L" * 101,
        "LEAK-CANARY-reason",
        "caf\u00e9",
        "trailing\n",
    ]
    wanted = [
        *items("A", stale=2, denied=3, skipped=4, failed=5),
        *(Item(f"h{n}", "A", "skipped", text) for n, text in enumerate(hostile)),
        Item("long", "A", "skipped", "K" * 100),
    ]
    async with make_rig(db_url) as rig:
        await seed(rig, wanted, NAMES)
        stored = await rig.rows("SELECT reason FROM coverage_items WHERE state = 'skipped'")
        assert {row[0] for row in stored} >= set(hostile)  # the control: they are in the catalog
        found = (await report(capsys, db_url))[await name_of(rig)]
        shown = [await run(capsys, db_url), await run(capsys, db_url, "--json")]
    assert collection(found, "A")["reasons"] == [
        {"state": "stale", "reason": "newer_revision", "items": 2},
        {"state": "denied", "reason": "denied", "items": 3},
        {"state": "skipped", "reason": "over_the_rule", "items": 4},
        {"state": "skipped", "reason": "K" * 100, "items": 1},
        {"state": "skipped", "reason": "other", "items": len(hostile)},
        {"state": "failed", "reason": "FetchBroke", "items": 5},
    ]
    for code, out, err in shown:
        assert code == 0
        for text in ("with spaces", "detail", "bell", "bidi", "L" * 101, "CANARY", "caf", "trail"):
            assert text not in out + err


async def test_fifty_reasons_are_shown_and_the_rest_are_summed(
    db_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    wanted = [
        Item(f"c{n}-{copy}", "A", "skipped", f"code_{n:02}")
        for n in range(60)
        for copy in range(3 if n >= 50 else 2 if n >= 10 else 1)
    ]
    async with make_rig(db_url) as rig:
        await seed(rig, wanted, NAMES)
        found = collection((await report(capsys, db_url))[await name_of(rig)], "A")
    reasons = found["reasons"]
    assert len(reasons) == 51
    assert [each["reason"] for each in reasons[:11]] == [
        *(f"code_{n}" for n in range(50, 60)),
        "code_10",
    ]
    assert reasons[-1] == {"state": "skipped", "reason": "other", "items": 10}
    assert sum(each["items"] for each in reasons) == found["skipped"] == len(wanted)


async def test_the_pass_states_are_told_apart(
    db_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    async with make_rig(db_url) as none, make_rig(db_url) as partial, make_rig(db_url) as full:
        partial.connector.partial = True
        for rig in (partial, full):
            add(rig, "x", None)
            await rig.sync()
        found = await report(capsys, db_url)
        names = [await name_of(rig) for rig in (none, partial, full)]
        ends = [
            await rig.one("SELECT max(finished_at) FROM sync_runs WHERE source_id = %s", rig_id)
            for rig, rig_id in ((partial, partial.source_id), (full, full.source_id))
        ]
        _, out, _ = await run(capsys, db_url, names[0])
    assert (found[names[0]]["last_pass"], found[names[0]]["partial"]) == (None, None)
    assert found[names[0]]["state"] == "on"
    for name, partly, end in zip(names[1:], (True, False), ends, strict=True):
        assert found[name]["partial"] is partly
        assert found[name]["last_pass"][:16] == end.isoformat()[:16]
    assert out.splitlines()[2:] == [
        "last_pass: -",
        "partial: -",
        "last_sync_error: -",
        "last_reconcile_error: -",
    ]


async def test_extraction_and_index_gaps(
    db_url: str, aconn: AConn, capsys: pytest.CaptureFixture[str]
) -> None:
    """One item for each kind and code, in a live collection and again in a retired one."""
    types: dict[str, str] = {}
    async with make_rig(db_url) as rig:
        for external_id, name in NAMES.items():
            rig.backend.collection(external_id, name)

        async def typed(ext: str) -> None:
            rig.connector.media_type = types.get(ext, "text/plain")

        rig.connector.hooks["fetch"] = typed
        for where in "AB":
            add(rig, f"{where}-good", where)
            types[f"{where}-none"] = "text/x-none"
            add(rig, f"{where}-none", where)
            add(rig, f"{where}-moved", where)
            types[f"{where}-moved"] = "text/x-corrupt"  # its first revision fails to extract
            add(rig, f"{where}-gone", where)
            for reason in FAILURE_REASONS:
                types[f"{where}-{reason}"] = f"text/x-{reason}"
                add(rig, f"{where}-{reason}", where)
            for reason in INDEX_REASONS:
                add(rig, f"{where}-i-{reason}", where)
        await rig.sync()
        adapters = [Adapter()]
        for reason in FAILURE_REASONS:
            essence = f"text/x-{reason}"
            adapters.append(Adapter(f"f-{reason}", essences=(essence,), fails=reason))
        await extract(rig, *adapters)
        for reason in GUARD_REASONS:  # codes only the job can give
            await rig.rows(
                "UPDATE extractions SET reason = %s, max_item_bytes = %s, timeout_ms = %s "
                "WHERE extractor = %s",
                reason,
                1000 if reason == "timeout" else None,
                1000 if reason == "timeout" else None,
                f"f-{reason}",
            )
        for where in "AB":
            await index(rig, f"{where}-good")
            await index(rig, f"{where}-moved")  # stays the entry of the first revision
            for reason in INDEX_REASONS:
                await index(rig, f"{where}-i-{reason}", reason)
            types[f"{where}-moved"] = "text/plain"
            rig.backend.change(f"{where}-moved", document("moved"))
            rig.backend.delete(f"{where}-gone")
        await rig.sync()
        await extract(rig, *adapters)
        for where in "AB":  # after the last extraction: nothing was made of these
            add(rig, f"{where}-late", where)
        await rig.sync()
        await collection_states.retire(aconn, await collection_id(rig, "B"))
        found = (await report(capsys, db_url))[await name_of(rig)]

    same: dict[tuple[str, str | None], int] = {
        ("not_extracted", None): 1,
        ("no_extractor", None): 1,
    }
    same |= {("extraction_failed", reason): 1 for reason in FAILURE_REASONS}
    same |= {("index_incomplete", reason): 1 for reason in INDEX_REASONS}
    # Not indexed: late, none, moved (an entry of another revision) and the eight that failed.
    assert missing(found, "A") == same | {("not_indexed", None): 3 + len(FAILURE_REASONS)}
    assert missing(found, "B") == same
    live, retired = collection(found, "A"), collection(found, "B")
    assert (live["retired"], retired["retired"]) == (False, True)
    assert live["indexed"] == retired["indexed"] == live["total"] == 4 + 8 + 8


async def test_one_read_only_snapshot(
    db_url: str,
    aconn: AConn,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    modes: list[Any] = []
    async with make_rig(db_url) as rig:
        await seed(rig, items("A", indexed=3, failed=2), NAMES)
        await extract(rig)
        name = await name_of(rig)
        before = await report(capsys, db_url)

        states, groups = source_overview.states, gap_reads.fetched_groups

        async def change(statement: str) -> None:
            async with await psycopg.AsyncConnection.connect(db_url, autocommit=True) as other:
                await other.execute(statement.encode())

        async def after_the_first(*args: Any, **kwargs: Any) -> Any:
            found = await states(*args, **kwargs)
            await change("UPDATE coverage_items SET reason = 'Changed' WHERE state = 'failed'")
            await change("UPDATE coverage_sources SET partial = true")
            return found

        async def before_the_last(conn: Any, source_id: Any) -> Any:
            cursor = await conn.execute(b"SHOW transaction_read_only")
            modes.append(await cursor.fetchone())
            await change("UPDATE assets SET deleted_at = now()")
            return await groups(conn, source_id)

        with monkeypatch.context() as patched:
            patched.setattr(source_overview, "states", after_the_first)
            patched.setattr(gap_reads, "fetched_groups", before_the_last)
            assert await report(capsys, db_url) == before
        assert modes == [("on",)]
        after = await report(capsys, db_url)
    assert after[name]["collections"] == []  # the control: the changes were committed
    assert after[name]["partial"] is True


async def test_a_statement_over_the_bound_fails_with_fixed_text(
    db_url: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async with make_rig(db_url) as rig:
        await seed(rig, items("A", indexed=1), NAMES)
        monkeypatch.setattr(gap_reads, "FETCHED", "SELECT pg_sleep(20), %s::uuid")
        code, out, err = await run(capsys, db_url, "--timeout-seconds", "1")
    assert (code, out) == (1, "")
    assert "gaps: the command failed" in err.splitlines()
    assert '"exc_type": "QueryCanceled"' in err
    assert "pg_sleep" not in err
