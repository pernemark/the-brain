"""The gap report says that a source's syncs fail (M12-131): ``last_sync_error`` and
``last_reconcile_error`` of the command, its route and its tool. Synthetic data only; real
PostgreSQL."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from brain.core.catalog import source_overview, sources
from brain.core.connector_api import ConnectorError
from brain.operations import gaps
from tests.core.engine_support import make_rig
from tests.operations.fact_support import Catalog, Commands, ask, same, walk
from tests.operations.gap_support import AConn, name_of, report, run
from tests.operations.mcp_support import identities, serving
from tests.operations.onboard_support import Desk
from tests.operations.support import NOW
from tests.operations.test_gaps_cli import Counting
from tests.worker.support import restored_logging

pytestmark = pytest.mark.anyio

FIELDS = ("last_sync_error", "last_reconcile_error")
CANARY = "LEAK-CANARY"


@pytest.fixture(autouse=True)
def _logging() -> Iterator[None]:
    with restored_logging():
        yield


class SyncBroke(ConnectorError):
    pass


class ReconcileBroke(ConnectorError):
    pass


async def _fail(*_: Any) -> None:
    raise ReconcileBroke("fixed")


async def test_a_failing_sync_and_reconcile_are_named(
    db_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    async with make_rig(db_url) as rig:
        rig.add("x")
        await rig.sync("one")
        await rig.reconcile("first")
        name = await name_of(rig)
        before = (await report(capsys, db_url))[name]
        assert [before[each] for each in FIELDS] == [None, None]

        rig.connector.fail_changes = SyncBroke("fixed")
        with pytest.raises(SyncBroke):
            await rig.sync("two")
        found = (await report(capsys, db_url))[name]
        assert [found[each] for each in FIELDS] == ["SyncBroke", None]
        assert found["last_pass"] == before["last_pass"]
        _, out, _ = await run(capsys, db_url, name, "--only-gaps")
        assert out.splitlines()[4:6] == [
            "last_sync_error: SyncBroke",
            "last_reconcile_error: -",
        ]

        rig.connector.fail_changes = None
        await rig.sync("three")
        found = (await report(capsys, db_url))[name]
        assert [found[each] for each in FIELDS] == [None, None]

        rig.connector.hooks["discover"] = _fail
        with pytest.raises(ReconcileBroke):
            await rig.reconcile("second")
        await rig.sync("four")  # the sync works all the same
        found = (await report(capsys, db_url))[name]
        assert [found[each] for each in FIELDS] == [None, "ReconcileBroke"]

        del rig.connector.hooks["discover"]
        await rig.reconcile("third")
        found = (await report(capsys, db_url))[name]
        assert [found[each] for each in FIELDS] == [None, None]


async def _runs(conn: AConn, source: UUID, *runs: tuple[str, str, str | None]) -> None:
    """``(kind, status, error class)``, the oldest first."""
    for number, (kind, status, error) in enumerate(runs):
        started = NOW + timedelta(minutes=number)
        await conn.execute(
            "INSERT INTO sync_runs (source_id, kind, started_at, finished_at, status, counts) "
            "VALUES (%s, %s, %s, %s, %s, %s::jsonb)",
            (
                source,
                kind,
                started,
                None if status == "running" else started,
                status,
                json.dumps({} if error is None else {"error_class": error}),
            ),
        )


Cases = dict[str, tuple[list[tuple[str, str, str | None]], str | None]]


async def _source(conn: AConn, name: str) -> UUID:
    return (await sources.upsert(conn, name=name, connector_type="fake")).id


def _cases(kind: str) -> Cases:
    return {
        "no-run": ([], None),
        "running": ([(kind, "failed", "Earlier"), (kind, "running", None)], None),
        "success": ([(kind, "succeeded", None)], None),
        "failure": ([(kind, "failed", "Broke")], "Broke"),
        "failure-after-success": ([(kind, "succeeded", None), (kind, "failed", "Late")], "Late"),
        "success-after-failure": ([(kind, "failed", "Broke"), (kind, "succeeded", None)], None),
    }


TABLE: dict[str, Cases] = {
    "last_sync_error": _cases("incremental")
    | {
        "backfill-after-incremental": (
            [("incremental", "failed", "Older"), ("backfill", "failed", "Newer")],
            "Newer",
        ),
        "success-of-a-backfill": (
            [("incremental", "failed", "Older"), ("backfill", "succeeded", None)],
            None,
        ),
    },
    "last_reconcile_error": _cases("reconcile"),
}
OTHER = {"last_sync_error": "last_reconcile_error", "last_reconcile_error": "last_sync_error"}


@pytest.mark.parametrize("field", FIELDS)
async def test_each_value_is_that_of_the_latest_run(db_url: str, aconn: AConn, field: str) -> None:
    await identities(aconn)
    made = {}
    for case, (runs, _) in TABLE[field].items():
        made[case] = await _source(aconn, case)
        await _runs(aconn, made[case], *runs)
    told = "last_sync" if field == "last_sync_error" else "last_reconcile"
    async with serving(db_url) as server:
        listed = await same(server, "list_gaps")
        found = {each["name"]: each for each in listed["sources"]}
        for case, (_, expected) in TABLE[field].items():
            assert (case, found[case][field], found[case][OTHER[field]]) == (case, expected, None)
            answer = await server.console.get(f"/api/sources/{made[case]}")
            assert answer.status_code == 200, answer.text
            latest = answer.json()["source"][told]
            assert (None if latest is None else latest["error_class"]) == expected, case


async def test_every_form_and_page_gives_the_same(db_url: str, aconn: AConn, desk: Desk) -> None:
    catalog = Catalog(aconn)
    await identities(aconn)
    source = await _source(aconn, "paged")
    for external_id in "ABC":
        await catalog.item(
            source,
            await catalog.collection(source, external_id),
            state="failed",
            reason="FetchBroke",
        )
    await _runs(aconn, source, ("incremental", "failed", "Broke"), ("reconcile", "failed", "Torn"))
    wanted = ("Broke", "Torn")
    commands = Commands(desk)
    async with serving(db_url) as server:
        for arguments, argv in (({}, ()), ({"only_gaps": True}, ("--only-gaps",))):
            (whole,) = (await same(server, "list_gaps", **arguments))["sources"]
            (command,) = (await commands.gaps(*argv))["sources"]
            lines = await commands.lines(gaps.main, *argv)
            assert tuple(whole[each] for each in FIELDS) == wanted
            assert tuple(command[each] for each in FIELDS) == wanted
            assert {f"{key}: {value}" for key, value in zip(FIELDS, wanted, strict=True)} <= set(
                lines
            )
            pages = [
                page async for page in walk(server, "list_gaps", "sources", limit=1, **arguments)
            ]
            assert len(pages) == 3
            for page in pages:
                (head,) = page["sources"]
                assert tuple(head[each] for each in FIELDS) == wanted


async def test_a_stored_text_that_is_no_class_name_is_never_shown(
    db_url: str,
    aconn: AConn,
    desk: Desk,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("BRAIN_LOG_LEVEL", "DEBUG")
    caplog.set_level(logging.DEBUG)
    await identities(aconn)
    source = await _source(aconn, "hostile")
    text = f"{CANARY} is no\nclass name"
    await _runs(aconn, source, ("incremental", "failed", text), ("reconcile", "failed", text))
    commands = Commands(desk)
    async with serving(db_url) as server:
        answer = await ask(server, "list_gaps")
        told = await server.call("list_gaps", {})
    outputs = [
        answer.text,
        told.text,
        *await commands.lines(gaps.main),
        *await commands.lines(gaps.main, "--json"),
    ]
    assert tuple(answer.json()["sources"][0][each] for each in FIELDS) == ("Exception",) * 2
    assert CANARY not in "".join(outputs)
    for record in caplog.records:
        assert CANARY not in repr(record.__dict__) + record.getMessage()


async def test_one_statement_more_for_each_source(
    aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog = Catalog(aconn)
    for name, collections in (("few", 1), ("many", 12)):
        source = await _source(aconn, name)
        for number in range(collections):
            await catalog.item(source, await catalog.collection(source, f"c{number}"))

    async def statements(name: str | None) -> list[str]:
        conn: Any = Counting(aconn)
        await gaps.report(conn, name, only_gaps=False, timeout_seconds=60)
        return [str(each) for each in conn.statements]

    async def without() -> dict[str | None, int]:
        async def none(*_: Any) -> tuple[None, None]:
            return None, None

        with monkeypatch.context() as patched:
            patched.setattr(source_overview, "last_runs", none)
            return {name: len(await statements(name)) for name in ("few", "many", None)}

    before = await without()
    for asked, count in (("few", 1), ("many", 1), (None, 2)):
        found = await statements(asked)
        assert len(found) - before[asked] == count
        assert not [each for each in found if "config" in each]
