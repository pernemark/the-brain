"""The gap report counts items whose permissions could not be read (M12-50). Every report is read as
a user of the database role ``operator`` (M12-36). Synthetic data only; real PostgreSQL."""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import sys
import time
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.connectors.files.backend import Unreadable
from brain.connectors.files.local_backend import LocalBackend
from brain.core.catalog import evidence, gap_counts, source_overview, source_removal, sources
from brain.operations import gaps
from brain.operations.database_grants_policy import Role
from brain.permissions import collection_states
from tests.connectors.files.engine_rig import files_rig
from tests.connectors.files.support import is_root, needs_known_evidence
from tests.core.engine_support import Rig, make_rig
from tests.operations.database_role_support import (
    RoleSet,
    command_environment,
    granted_database,
    role_set,
)
from tests.operations.gap_support import (
    SIX,
    AConn,
    Item,
    add,
    collection,
    collection_id,
    extract,
    index,
    missing,
    name_of,
    report,
    run,
    seed,
)
from tests.operations.test_gaps_cli import SEED, Counting

pytestmark = pytest.mark.anyio

NAMES = {"A": "First", "B": "Second", "C": "Third"}
UNKNOWN, ERROR, MISSING = (
    (f"permission_{status}", None) for status in ("unknown", "error", "missing")
)
CANARY = "LEAK-CANARY"


@pytest.fixture(scope="module")
def roles() -> Iterator[RoleSet]:
    with role_set() as made:
        yield made


@pytest.fixture
def db_url(roles: RoleSet) -> Iterator[str]:
    """A database of the test's own, with the rights of the roles; the URL is the owner's."""
    with granted_database(roles) as url:
        yield url


@pytest.fixture
def operator(roles: RoleSet, db_url: str) -> str:
    return roles.url(db_url, Role.OPERATOR)


def permissions(source: dict[str, Any], external_id: str | None) -> dict[tuple[str, None], int]:
    """The permission counts of a collection, without the other gaps."""
    return {
        (kind, None): items
        for (kind, _), items in missing(source, external_id).items()
        if kind.startswith("permission_")
    }


async def reads(rig: Rig, conn: AConn, ext: str, *statuses: str | None) -> None:
    """The evidence of the item is exactly these reads, oldest first; None: no evidence row."""
    asset_id = UUID(str((await rig.asset(ext))[0]))
    await evidence.forget(conn, [asset_id])
    start = datetime.now(UTC) - timedelta(minutes=len(statuses))
    for number, status in enumerate(statuses):
        if status is not None:
            principals = [rig.principal("g")] if status == "known" else []
            at = start + timedelta(minutes=number)
            made = await evidence.record(conn, asset_id, status, principals, at)
            assert made.is_current


async def test_the_three_counts_are_exact_and_per_collection(
    db_url: str, operator: str, aconn: AConn, capsys: pytest.CaptureFixture[str]
) -> None:
    held: dict[str, tuple[str | None, Sequence[str | None]]] = {
        "a-known-1": ("A", ["known"]),
        "a-known-2": ("A", ["known"]),
        "a-unknown-1": ("A", ["unknown"]),
        "a-unknown-2": ("A", ["unknown"]),
        "a-error": ("A", ["error"]),
        "a-missing-1": ("A", [None]),
        "a-missing-2": ("A", [None]),
        "a-missing-3": ("A", [None]),
        "a-mended": ("A", ["unknown", "known"]),
        "a-broken": ("A", ["known", "unknown"]),
        "a-unknown-then-error": ("A", ["unknown", "error"]),
        "a-late": ("A", ["known"]),
        "a-gone-unknown": ("A", ["unknown"]),
        "a-gone-error": ("A", ["error"]),
        "a-gone-missing": ("A", [None]),
        "b-unknown": ("B", ["unknown"]),
        "b-error-1": ("B", ["error"]),
        "b-error-2": ("B", ["error"]),
        "c-known": ("C", ["known"]),
        "none-missing": (None, [None]),
    }
    async with make_rig(db_url) as rig, make_rig(db_url) as other:
        rig.backend.unknown.add("a-not-fetched")
        await seed(rig, [Item("a-not-fetched", "A", "failed", "FetchBroke")], NAMES)
        await seed(other, [], NAMES)
        for ext, (where, _) in held.items():
            add(rig, ext, where)
            add(other, ext, "C")
        await rig.sync()
        await other.sync()
        for ext, (_, statuses) in held.items():
            await reads(rig, aconn, ext, *statuses)
            await reads(other, aconn, ext, "unknown")
        add(other, "elsewhere", None)  # no collection either: only the source tells it from ours
        await other.sync()
        await reads(other, aconn, "elsewhere", "error")
        late = UUID(str((await rig.asset("a-late"))[0]))
        hour = timedelta(hours=1)
        stored = await evidence.record(aconn, late, "error", [], datetime.now(UTC) - hour)
        assert not stored.is_current
        # Read, and it lets nobody in: that is known, so it is no gap.
        nobody = UUID(str((await rig.asset("a-known-2"))[0]))
        assert (await evidence.record(aconn, nobody, "known", [], datetime.now(UTC))).is_current
        await rig.rows(
            "UPDATE assets SET deleted_at = now() WHERE source_id = %s AND external_id LIKE %s",
            rig.source_id,
            "a-gone-%",
        )
        status = "SELECT status FROM permission_evidence WHERE id = %s"
        not_fetched = (await rig.asset("a-not-fetched"))[4]
        assert await rig.one(status, not_fetched) == "unknown"  # the control

        found = await report(capsys, operator)
        one, two = found[await name_of(rig)], found[await name_of(other)]
    assert permissions(one, "A") == {UNKNOWN: 3, ERROR: 2, MISSING: 3}
    assert permissions(one, "B") == {UNKNOWN: 1, ERROR: 2}
    assert permissions(one, "C") == {}
    assert permissions(one, None) == {MISSING: 1}
    assert permissions(two, "C") == {UNKNOWN: len(held)}
    assert permissions(two, None) == {ERROR: 1}


async def test_a_retired_collection_and_a_removed_source(
    db_url: str, operator: str, aconn: AConn, capsys: pytest.CaptureFixture[str]
) -> None:
    async with make_rig(db_url) as rig:
        await seed(rig, [], NAMES)
        for where in "AB":
            for status in ("unknown", "error", None):
                add(rig, f"{where}-{status}", where)
        await rig.sync()
        for where in "AB":
            for status in ("unknown", "error", None):
                await reads(rig, aconn, f"{where}-{status}", status)
        every = {UNKNOWN: 1, ERROR: 1, MISSING: 1}
        name = await name_of(rig)
        found = (await report(capsys, operator))[name]
        assert permissions(found, "A") == permissions(found, "B") == every

        await collection_states.retire(aconn, await collection_id(rig, "B"))
        found = (await report(capsys, operator))[name]
        assert collection(found, "B")["retired"] is True
        assert collection(found, "B")["total"] == 3
        assert permissions(found, "B") == {}
        assert permissions(found, "A") == every

        await source_removal.remove(aconn, rig.source_id)
        assert await report(capsys, operator) == {}
        found = (await report(capsys, operator, name))[name]
        assert found["state"] == source_overview.REMOVED
        # As `not_indexed`: a removed source is shown only when named, with its own numbers.
        assert missing(found, "A")[("not_indexed", None)] == 3
        assert permissions(found, "A") == every


async def test_they_are_gaps_in_the_lines_and_for_only_gaps(
    db_url: str, operator: str, aconn: AConn, capsys: pytest.CaptureFixture[str]
) -> None:
    async with make_rig(db_url) as rig:
        await seed(rig, [], NAMES)
        exts = ("A-unknown", "A-error", "A-missing", "B-known")
        for ext in exts:
            add(rig, ext, ext[0])
        await rig.sync()
        await extract(rig)
        for ext in exts:
            await index(rig, ext)
        # Nothing else is missing: extracted, indexed, and in the state `indexed`.
        name = await name_of(rig)
        assert (await report(capsys, operator, "--only-gaps"))[name]["collections"] == []
        for ext, status in zip(exts, ("unknown", "error", None, "known"), strict=True):
            await reads(rig, aconn, ext, status)

        code, out, _ = await run(capsys, operator, "--only-gaps")
        found = (await report(capsys, operator, "--only-gaps"))[name]
    assert code == 0
    assert [each["external_id"] for each in found["collections"]] == ["A"]
    assert collection(found, "A")["gaps"] == [
        {"kind": f"permission_{status}", "code": None, "items": 1}
        for status in ("unknown", "error", "missing")
    ]
    assert out.splitlines()[-3:] == [
        f"gap: permission_{status}\tcode: -\titems: 1" for status in ("unknown", "error", "missing")
    ]


def share(tmp_path: Path, mode: int) -> Path:
    """A share of three files; ``two.txt`` has ``mode``."""
    root = tmp_path.resolve() / "share"
    root.mkdir()
    for name in ("one.txt", "two.txt", "three.txt"):
        (root / name).write_text(f"synthetic {name}")
        (root / name).chmod(0o644)
    (root / "two.txt").chmod(mode)
    return root


async def share_counts(operator: str, tmp_path: Path) -> tuple[dict[str, int], dict[str, int]]:
    """What the command, as a process, says of the three files: the states that are not zero, and
    the permission gaps."""
    done = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "brain.operations.gaps", "files-engine", "--json"],
        env=command_environment(operator, tmp_path / "secrets"),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    (source,) = json.loads(done.stdout)["sources"]
    (each,) = source["collections"]
    assert (each["total"], each["without_state"]) == (3, 0)
    gaps_ = {gap["kind"]: gap["items"] for gap in each["gaps"]}
    return (
        {state: each[state] for state in SIX if each[state]},
        {kind: items for kind, items in gaps_.items() if kind.startswith("permission_")},
    )


async def test_a_file_whose_rights_are_unknown_and_then_mended(
    db_url: str, operator: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through the file-share connector and the real sync. The platform reads the file, but others
    may read it and its group may not (0o604): the connector calculates no such rights."""
    needs_known_evidence()
    root = share(tmp_path, 0o604)
    async with files_rig(db_url, root, monkeypatch) as rig:
        await rig.sync()
        assert await share_counts(operator, tmp_path) == (
            {"indexed": 3},
            {"permission_unknown": 1},
        )
        (root / "two.txt").chmod(0o644)
        await rig.sync()
        assert await share_counts(operator, tmp_path) == ({"indexed": 3}, {})


async def test_a_file_that_the_platform_cannot_read_either_is_denied(
    db_url: str, operator: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Others may read the file, its owner, the platform's user, may not (0o044). Its content was
    not fetched, so its evidence is ``error`` whatever its rights are (``docs/work/M12-100.md``,
    amendment, point 1): the report names it once, as ``denied`` (decision 1
    counts fetched items). A user that no mode stops gets the refusal of the open from the test."""
    needs_known_evidence()
    root = share(tmp_path, 0o044)
    async with files_rig(db_url, root, monkeypatch) as rig:
        with monkeypatch.context() as patched:
            if is_root():
                read_file = LocalBackend.read_file

                async def refused(self: LocalBackend, path: tuple[str, ...], *rest: int) -> Any:
                    if path == ("two.txt",):
                        raise Unreadable
                    return await read_file(self, path, *rest)

                patched.setattr(LocalBackend, "read_file", refused)
            await rig.sync()
        status = "SELECT status FROM permission_evidence WHERE id = %s"
        current = "SELECT current_evidence_id FROM assets WHERE path = 'two.txt'"
        assert await rig.one(status, await rig.one(current)) == "error"  # the control
        assert await share_counts(operator, tmp_path) == ({"indexed": 2, "denied": 1}, {})
        (root / "two.txt").chmod(0o644)
        await rig.sync()
        assert await share_counts(operator, tmp_path) == ({"indexed": 3}, {})


async def test_nothing_of_the_items_or_their_evidence_leaves(
    db_url: str,
    operator: str,
    aconn: AConn,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("BRAIN_LOG_LEVEL", "DEBUG")
    caplog.set_level(logging.DEBUG)
    async with make_rig(db_url) as rig:
        await seed(rig, [], NAMES)
        statuses = ("unknown", "error", None, "known")
        for status in statuses:
            add(rig, f"{CANARY}-{status}", "A")
        await rig.sync()
        await rig.rows("UPDATE assets SET title = %s, path = %s || id", *(f"{CANARY}-t",) * 2)
        now = datetime.now(UTC)
        for status in statuses:
            ext = f"{CANARY}-{status}"
            await reads(rig, aconn, ext, None)
            asset_id = UUID(str((await rig.asset(ext))[0]))
            if status is not None:
                granted = [f"{rig.connector_type}:group/{CANARY}"]
                await evidence.record(aconn, asset_id, "known", granted, now - timedelta(hours=1))
            if status in ("unknown", "error"):
                await evidence.record(aconn, asset_id, status, [], now - timedelta(minutes=1))
        ids = [str(row[0]) for row in await rig.rows("SELECT id FROM assets")]
        ids += [str(row[0]) for row in await rig.rows("SELECT id FROM permission_evidence")]
        assert len(ids) == 4 + 5
        outputs = [
            await run(capsys, operator, *argv) for argv in ((), ("--json",), ("--only-gaps",))
        ]
        with monkeypatch.context() as patched:

            async def fails(*_: Any) -> Any:
                raise RuntimeError(f"{CANARY}-exception")

            patched.setattr(gap_counts, "count_unreadable", fails)
            outputs.append(await run(capsys, operator))
    assert [code for code, _, _ in outputs] == [0, 0, 0, 1]
    for _, out, _ in outputs[:3]:
        for status in ("unknown", "error", "missing"):
            assert f"permission_{status}" in out
    assert "exc_type" in outputs[-1][2]  # the control: records are captured
    logged = [repr(record.__dict__) + record.getMessage() for record in caplog.records]
    for text in [out + err for _, out, err in outputs] + logged:
        assert CANARY not in text
        assert not [each for each in ids if each in text]


async def test_the_counts_are_of_the_one_snapshot(
    db_url: str,
    operator: str,
    aconn: AConn,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with make_rig(db_url) as rig:
        await seed(rig, [], NAMES)
        for ext in ("one", "two"):
            add(rig, ext, "A")
        await rig.sync()
        await reads(rig, aconn, "one", "unknown")
        before = await report(capsys, operator)
        count = evidence.count_unreadable
        modes: list[Any] = []

        async def after_a_change(conn: Any, source_id: UUID) -> Any:
            modes.append(await (await conn.execute(b"SHOW transaction_read_only")).fetchone())
            await reads(rig, aconn, "two", "error")
            return await count(conn, source_id)

        with monkeypatch.context() as patched:
            patched.setattr(gap_counts, "count_unreadable", after_a_change)
            assert await report(capsys, operator) == before
        after = (await report(capsys, operator))[await name_of(rig)]
    assert modes == [("on",)]
    assert permissions(after, "A") == {UNKNOWN: 1, ERROR: 1}  # the control: it was committed


async def test_the_statement_keeps_its_time_limit(
    db_url: str, operator: str, aconn: AConn, capsys: pytest.CaptureFixture[str]
) -> None:
    """The evidence table is held by another session: only this statement of the report reads it."""
    async with make_rig(db_url):
        async with aconn.transaction():
            await aconn.execute("LOCK TABLE permission_evidence IN ACCESS EXCLUSIVE MODE")
            started = time.monotonic()
            code, out, err = await run(capsys, operator, "--timeout-seconds", "1")
            elapsed = time.monotonic() - started
        assert (code, out) == (1, "")
        assert '"exc_type": "QueryCanceled"' in err
        assert "permission_evidence" not in err
        assert elapsed < 20
        assert (await run(capsys, operator))[0] == 0


# An older read of every item, and a current one with each status or none in turn.
EVIDENCE = (
    "INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
    "SELECT id, 'unknown', '{}', now() - interval '1 day' FROM assets WHERE source_id = %(s)s",
    "WITH made AS (INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
    "SELECT id, (ARRAY['known', 'unknown', 'error'])[1 + substr(external_id, 2)::int %% 4], "
    "'{}', now() FROM assets WHERE source_id = %(s)s AND substr(external_id, 2)::int %% 4 < 3 "
    "RETURNING id, asset_id) "
    "UPDATE assets a SET current_evidence_id = m.id FROM made m WHERE m.asset_id = a.id",
)


async def test_the_cost_with_200_000_items(
    aconn: AConn, operator: str, capsys: pytest.CaptureFixture[str]
) -> None:
    sizes = {"large": 200_000, "small": 20}
    made = {}
    # The seed is consistent by itself: without a foreign key check for each row it takes seconds.
    await aconn.execute("SET session_replication_role = replica")
    for name, number in sizes.items():
        made[name] = (await sources.upsert(aconn, name=name, connector_type="fake")).id
        for statement in (*SEED[:4], *EVIDENCE):  # the items and their revisions
            await aconn.execute(statement.encode(), {"s": made[name], "n": number})
    await aconn.execute("ANALYZE")

    asked = {}
    async with await psycopg.AsyncConnection.connect(operator, autocommit=True) as reader:
        for name, number in sizes.items():
            conn: Any = Counting(reader)
            started = time.monotonic()
            (found,) = await gaps.report(conn, name, only_gaps=False, timeout_seconds=60)
            elapsed = time.monotonic() - started
            started = time.monotonic()
            await evidence.count_unreadable(reader, made[name])
            alone = time.monotonic() - started
            total = {
                kind: sum(gap["items"] for each in found["collections"] for gap in each["gaps"]
                          if gap["kind"] == kind)
                for kind, _ in (UNKNOWN, ERROR, MISSING)
            }  # fmt: skip
            assert set(total.values()) == {number // 4}
            assert elapsed < 30
            asked[name] = conn.statements
            with capsys.disabled():
                print(f"\nM12-50 {name}: report {elapsed:.3f} s, the statement {alone:.3f} s")
    assert asked["large"] == asked["small"]
