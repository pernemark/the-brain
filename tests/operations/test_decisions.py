"""``python -m brain.operations.decisions`` on real PostgreSQL (``docs/work/M12-84.md`` criteria 1,
2, 3 and 6): a database that goes back is a copy that was made before people decided more. The case
with the evaluator is in ``test_restored_rights.py``, the role in ``test_decisions_roles.py``.

Mutations, each alone, each red: one of the six tables left out of ``save``; an identity that is off
left out; the exit code 4; ``sources-off`` without the ones that cannot be read; a table that is
missing in the list.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core import service_identities as si
from brain.core.catalog import secret_bindings, source_removal, sources
from brain.core.secret_binding_policy import config_digest
from brain.operations import decisions, decisions_commands, decisions_file_calc
from brain.operations.decisions_origin_calc import MAY_COUNT, SHOWS_NOTHING
from brain.permissions import collection_states
from tests.core.operator_request_support import put
from tests.operations.decision_tables import EMPTIED, NOT_DECIDED, SAVED
from tests.operations.decisions_support import backup_of, run, saved, told
from tests.operations.onboard_support import Desk

pytestmark = pytest.mark.anyio
AConn = psycopg.AsyncConnection[Any]
CANARY = "pw-CANARY-5f1d"
HOSTILE = "bad\x1b[2J\nsource: \u202ename"
WAITING = (
    "SELECT 1 FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND datname = current_database()"
)
UNREADABLE = '{"limit": 1e5000}'


async def add(conn: AConn, name: str, config: dict[str, Any] | None = None, **more: Any) -> UUID:
    row = await sources.upsert(conn, name=name, connector_type="web", config=config, **more)
    return row.id


async def approve(conn: AConn, source_id: UUID, *names: str) -> str:
    row = await sources.get(conn, source_id)
    assert row is not None
    digest = config_digest(row.connector_type, row.config)
    await secret_bindings.bind(
        conn, source_id, names, expected_config_digest=digest, settings_named=None
    )
    return digest


async def retire(conn: AConn, source_id: UUID, external_id: str) -> None:
    made = await sources.upsert_collection(conn, source_id, external_id)
    assert await collection_states.retire(conn, made.id) is not None


TWO = {"first_ref": "first", "second_ref": "second", "page": "https://docs.example.org/"}


def line(*values: str) -> str:
    keys = ("access", "about", "name", "key", "was", "is")
    return "\t".join(f"{key}: {value}" for key, value in zip(keys, values, strict=True))


async def before_the_backup(conn: AConn) -> dict[str, UUID]:
    """What the backup has: every kind of decision is still to come."""
    names = ("settings", "off", "removed", "late")
    made = {name: await add(conn, name, {"page": "1"}) for name in names}
    for name in ("unapproved", "fewer"):
        made[name] = await add(conn, name, TWO)
        await approve(conn, made[name], "first", "second")
    made["shut"] = await add(conn, "shut")
    await sources.upsert_collection(conn, made["shut"], "space")
    made["broken"] = await add(conn, "broken")
    await conn.execute("UPDATE sources SET config = %s WHERE id = %s", (UNREADABLE, made["broken"]))
    for name in ("reader", "narrow"):
        await si.add(conn, name)
        await si.set_principals(conn, name, ["web:group/a", "web:group/b"])
        await si.set_sources(conn, name, [made["off"], made["late"]])
    return made


async def decided_since(conn: AConn, made: dict[str, UUID]) -> None:
    """What a restore of the backup loses."""
    await sources.upsert(
        conn, name="settings", connector_type="web", config={"page": "2"}, schedule="0 3 * * *"
    )
    assert await sources.disable(conn, made["off"])
    assert await source_removal.remove(conn, made["removed"])
    assert await secret_bindings.unbind(conn, made["unapproved"])
    await approve(conn, made["fewer"], "second")
    await retire(conn, made["shut"], "space")
    await retire(conn, made["late"], "since")
    assert await si.set_enabled(conn, "reader", False)
    await si.set_principals(conn, "narrow", ["web:group/b"])
    await si.set_sources(conn, "narrow", [made["late"]])
    await si.add(conn, "since")


async def test_each_decision_that_a_restore_lost_has_its_line(desk: Desk) -> None:
    """Criterion 1, with ``compare`` before ``sources-off`` and after it (amendment, point 5)."""
    async with await psycopg.AsyncConnection.connect(desk.url, autocommit=True) as conn:
        made = await before_the_backup(conn)
    with backup_of(desk.url) as older:
        async with await psycopg.AsyncConnection.connect(desk.url, autocommit=True) as conn:
            await decided_since(conn, made)
        file = await saved(desk)
        same = await run(desk, "compare", str(file))
        broken = line("-", "settings", "broken", "-", "unreadable", "unreadable")
        assert (same.code, told(same), same.err) == (4, (SHOWS_NOTHING, [broken]), "")

        digest = config_digest("web", TWO)
        both, second = f"first, second (digest {digest})", f"second (digest {digest})"
        lost = [
            line("more", "approval", "fewer", "-", second, both),
            line("more", "approval", "unapproved", "-", "-", both),
            line("more", "collection", "late", "since", "retired", "not there yet"),
            line("more", "collection", "shut", "space", "retired", "not retired"),
            line("more", "identity", "reader", "-", "off", "on"),
            line("more", "identity principal", "narrow", "-", "-", "web:group/a"),
            line("more", "identity source", "narrow", "-", "-", "off"),
        ]
        rest = [
            line("-", "identity", "since", "-", "on", "absent"),
            broken,
            line("-", "settings", "settings", "page", "set", "set to another value"),
            line("-", "settings", "settings", "schedule", "0 3 * * *", "-"),
        ]
        found = await run(desk, "compare", str(file), url=older)
        assert (found.code, found.err) == (4, "")
        assert told(found) == (
            MAY_COUNT,
            [
                line("more", "source", "off", "-", "off", "on"),
                line("more", "source", "removed", "-", "removed", "on"),
                *lost,
                *rest,
            ],
        )

        assert (await run(desk, "sources-off", url=older)).code == 0
        found = await run(desk, "compare", str(file), url=older)
        on = ("broken", "fewer", "late", "settings", "shut", "unapproved")
        assert told(found)[1] == [
            line("more", "source", "removed", "-", "removed", "off"),
            *lost,
            *(line("-", "source", name, "-", "on", "off") for name in on),
            *rest,
        ]


async def test_no_difference_is_one_line_about_the_file_and_changes_nothing(
    desk: Desk, aconn: AConn
) -> None:
    await add(aconn, "wiki", TWO)
    await si.add(aconn, "reader")
    before = await desk.everything()
    file = await saved(desk)
    found = await run(desk, "compare", str(file))
    assert (found.code, told(found), found.err) == (0, (SHOWS_NOTHING, []), "")
    assert await desk.everything() == before


# --- what is saved --------------------------------------------------------------------------------


async def test_what_the_file_holds(desk: Desk, aconn: AConn) -> None:
    made = await add(aconn, "wiki", {"token_ref": "wiki_token", "page": "1"}, schedule="0 3 * * *")
    digest = await approve(aconn, made, "wiki_token")
    await retire(aconn, made, "space")
    await si.add(aconn, "reader")
    await si.set_principals(aconn, "reader", ["web:group/a"])
    await si.set_sources(aconn, "reader", [made])
    await si.set_enabled(aconn, "reader", False)
    file = json.loads((await saved(desk)).read_text())
    assert file.pop("made").keys() == {
        *("at", "system_identifier", "timeline", "database_oid", "sources_oid", "sources_file"),
        *("in_recovery", "server_started_at"),
    }
    assert file == {
        "version": 1,
        "sources": [
            {
                "id": str(made),
                "name": "wiki",
                "connector_type": "web",
                "state": "on",
                "unreadable": False,
                "digest": digest,
                "settings": {"token_ref": "wiki_token", "page": "1"},
                "schedule": "0 3 * * *",
                "reconcile_schedule": None,
                "approval": {"names": ["wiki_token"], "digest": digest},
            }
        ],
        "retired_collections": [{"source_id": str(made), "external_id": "space"}],
        "service_identities": [
            {
                "name": "reader",
                "state": "off",
                "principals": ["web:group/a"],
                "sources": [str(made)],
            }
        ],
    }


async def test_every_page_of_the_collections_is_read(
    desk: Desk, aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(collection_states, "MAX_LIMIT", 2)
    for name in ("a", "b"):
        made = await add(aconn, name)
        for number in range(5):
            await retire(aconn, made, f"c{number}")
    found = json.loads((await saved(desk)).read_text())["retired_collections"]
    assert len(found) == 10
    await aconn.execute("UPDATE collections SET retired_at = NULL")
    compared = await run(desk, "compare", str(desk.tmp / "decisions.json"))
    assert compared.out.count("is: not retired") == 10


async def test_two_saves_of_one_state_differ_only_in_made(desk: Desk, aconn: AConn) -> None:
    """And ``made`` only in the time. Whatever the order of the rows in the tables, and whatever has
    run or was touched since."""
    ids = [await add(aconn, name, TWO) for name in ("b", "ä", "a", "C")]
    for each in ids:
        await retire(aconn, each, "x")
        await approve(aconn, each, "second", "first")
    await si.add(aconn, "reader")
    await si.set_sources(aconn, "reader", ids)
    times: list[str] = []

    async def without_made() -> bytes:
        text = (await saved(desk)).read_bytes()
        rest, count = re.subn(rb' "made": \{[^{}]*\n \},\n', b"", text)
        assert count == 1
        times.append(json.loads(text)["made"]["at"])
        return rest

    first = await without_made()
    assert await without_made() == first
    await aconn.execute("UPDATE sources SET updated_at = now()")
    await si.set_sources(aconn, "reader", ids[::-1])
    await aconn.execute(
        "INSERT INTO sync_runs (source_id, kind, status, started_at) "
        "SELECT id, 'incremental', 'running', now() FROM sources"
    )
    assert await without_made() == first
    assert len(set(times)) == 3


async def test_a_planted_credential_is_in_no_output_and_a_name_moves_no_cursor(
    desk: Desk, aconn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    """Criterion 2, also for the line of a value that is not shown (amendment)."""
    made = await add(aconn, HOSTILE)
    planted = {"password": CANARY, "more": {"apiKey": [CANARY], "token_ref": f"{CANARY} !"}}
    await aconn.execute("UPDATE sources SET config = %s WHERE id = %s", (json.dumps(planted), made))
    await retire(aconn, made, "x\x9b\x07")
    file = await saved(desk)
    planted["password"] = f"{CANARY}-other"
    await aconn.execute(
        "UPDATE sources SET config = %s, schedule = %s WHERE id = %s",
        (json.dumps(planted), "\x1b]0;x", made),
    )
    outputs = [file.read_text()]
    compared = await run(desk, "compare", str(file))
    assert compared.code == 4
    assert told(compared)[1][0].endswith("was: set\tis: another value that is not shown")
    assert len(told(compared)[1]) == 2
    await aconn.execute("UPDATE collections SET retired_at = NULL")
    outputs += [compared.out, compared.err]
    for command in (("compare", str(file)), ("sources-off",), ("save",)):
        found = await run(desk, *command)
        outputs += [found.out, found.err]
    text = "".join(outputs)
    assert CANARY not in text + caplog.text
    assert r"bad\x1b[2J\x0asource: \u202ename" in text
    assert re.search(r"[^\t\n -~]", text) is None


async def test_settings_that_are_too_deep_are_unreadable_and_the_file_can_be_compared(
    desk: Desk, aconn: AConn
) -> None:
    made = await add(aconn, "wiki")
    depth = decisions_file_calc.MAX_DEPTH + 5
    deep = '{"a":' * depth + "1" + "}" * depth
    await aconn.execute("UPDATE sources SET config = %s WHERE id = %s", (deep, made))
    file = await saved(desk)
    assert json.loads(file.read_text())["sources"][0]["unreadable"] is True
    assert (await run(desk, "compare", str(file))).code == 4


async def test_output_that_does_not_arrive_is_a_failure(desk: Desk, aconn: AConn) -> None:
    """The bytes of a small file leave only at the flush."""
    args = decisions.parser().parse_args(["save"])
    full = open("/dev/full", "w")  # noqa: SIM115
    try:
        assert await asyncio.to_thread(decisions._run, args, full) == 1
    finally:
        with contextlib.suppress(OSError):
            full.close()
    assert "OSError" in "".join(desk.capsys.readouterr())


async def test_a_file_that_is_too_large_is_not_begun(
    desk: Desk, aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    await add(aconn, "wiki")
    monkeypatch.setattr(decisions_file_calc, "MAX_BYTES", 100)
    found = await run(desk, "save")
    assert (found.code, found.out) == (1, "")
    assert "keep it with pg_dump" in found.err


# --- the file that is compared --------------------------------------------------------------------


async def test_a_wrong_file_ends_with_2_before_the_database_is_asked(
    desk: Desk, tmp_path: Path
) -> None:
    desk.setting("database_port", "1")
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"password": CANARY}))
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    unread = (fifo, tmp_path, tmp_path / CANARY, "a\0b", "/dev/zero")
    said = {str(path): decisions.NO_FILE_TEXT for path in unread}
    for path, text in {**said, str(other): decisions.NOT_SAVED_TEXT}.items():
        found = await run(desk, "compare", path)
        assert (found.code, found.out, found.err) == (2, "", f"{text}\n"), path


def test_no_more_is_read_of_a_file_than_is_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(decisions_file_calc, "MAX_BYTES", 100)
    large = tmp_path / "large"
    large.write_bytes(b" " * 1000)
    assert len(decisions._bytes_of(large) or b"") == 101


@pytest.mark.parametrize(
    "argv", [(), ("compare",), ("save", CANARY), ("sources-off", CANARY), (CANARY,)]
)
async def test_a_wrong_use_repeats_nothing(desk: Desk, argv: tuple[str, ...]) -> None:
    found = await run(desk, *argv)
    assert (found.code, found.out) == (2, "")
    assert CANARY not in found.err


@pytest.mark.parametrize(
    ("command", "said"),
    [("save", "decisions: the command failed\n"), ("sources-off", "or not: run it again\n")],
)
async def test_any_other_failure_ends_with_1_and_its_class(
    desk: Desk, command: str, said: str
) -> None:
    desk.setting("database_user", CANARY)
    found = await run(desk, command)
    assert (found.code, found.out) == (1, "")
    assert found.err.endswith(said)
    assert "OperationalError" in found.err
    assert CANARY not in found.err


# --- sources-off ----------------------------------------------------------------------------------


async def switch_off(desk: Desk) -> decisions_commands.SwitchedOff:
    async with await psycopg.AsyncConnection.connect(desk.url, autocommit=True) as conn:
        return await decisions_commands.sources_off(conn)


async def test_every_source_goes_off_and_the_queue_is_empty(desk: Desk, aconn: AConn) -> None:
    """Criterion 3. Repeating it is no error."""
    await add(aconn, "on")
    await add(aconn, "off", enabled=False)
    broken = await add(aconn, "a broken one")
    await aconn.execute("UPDATE sources SET config = %s WHERE id = %s", (UNREADABLE, broken))
    removed = await add(aconn, "removed")
    await source_removal.remove(aconn, removed)
    await aconn.execute("UPDATE sources SET updated_at = now() - interval '1 day'")
    for person in (True, False):
        await put(aconn, "queued", needs_person=person, performer="runner", steps=[{"action": "x"}])
    waiting = await put(aconn, "waiting")
    query = (
        "SELECT name, enabled, removed_at IS NULL, updated_at > now() - interval '1 hour' "
        "FROM sources ORDER BY name"
    )
    found = await run(desk, "sources-off")
    assert found.code == 0
    assert found.out.splitlines() == [
        "switched_off: a broken one",
        "switched_off: on",
        "requests_taken_out: 2",
    ]
    assert await desk.rows(query) == [
        ("a broken one", False, True, True),
        ("off", False, True, True),
        ("on", False, True, True),
        ("removed", False, False, True),
    ]
    assert found.err.count("source disabled") == 2
    states = "SELECT number, state, lease_until <= now() FROM operator_requests ORDER BY number"
    lost = await desk.rows(states)
    assert [row[1:] for row in lost] == [("running", True), ("running", True), ("waiting", None)]
    assert lost[-1][0] == waiting
    again = await run(desk, "sources-off")
    assert (again.code, again.out) == (0, "switched_off: -\nrequests_taken_out: 0\n")
    assert "source disabled" not in again.err


@pytest.mark.parametrize(
    "held",
    [
        "SELECT 1 FROM sources WHERE name = 'b' FOR NO KEY UPDATE",
        "SELECT 1 FROM operator_requests FOR UPDATE",
    ],
)
async def test_a_row_that_somebody_holds_ends_it_and_nothing_is_changed(
    desk: Desk, aconn: AConn, monkeypatch: pytest.MonkeyPatch, held: str
) -> None:
    for name in ("a", "b"):
        await add(aconn, name)
    await put(aconn, "queued", needs_person=False)
    before = await desk.everything()
    monkeypatch.setattr(decisions_commands, "WAIT_SECONDS", 1)
    async with (
        await psycopg.AsyncConnection.connect(desk.url) as other,
        other.transaction(force_rollback=True),
    ):
        await other.execute(held.encode())
        found = await run(desk, "sources-off")
        with pytest.raises(decisions_commands.StillInUse) as caught:
            await switch_off(desk)
    assert caught.value.__context__ is None
    assert (found.code, found.out) == (1, "")
    assert "nothing was changed: a process still holds a row" in found.err
    assert "source disabled" not in found.err
    assert await desk.everything() == before
    assert (await run(desk, "sources-off")).code == 0


async def test_a_sync_that_goes_on_does_not_hold_it_up(desk: Desk, aconn: AConn) -> None:
    """A worker has no lock on the row but that of its foreign keys and of the code index: so the
    command says nothing about one that still runs, and the guide wants its process ended."""
    made = await add(aconn, "wiki")
    async with (
        await psycopg.AsyncConnection.connect(desk.url) as worker,
        worker.transaction(force_rollback=True),
    ):
        await worker.execute(
            "INSERT INTO collections (source_id, external_id, name) VALUES (%s, 'x', 'x')", (made,)
        )
        await worker.execute("SELECT 1 FROM sources FOR KEY SHARE")
        assert (await run(desk, "sources-off")).out.startswith("switched_off: wiki\n")


async def test_the_sources_are_locked_before_the_requests(desk: Desk, aconn: AConn) -> None:
    """The order of whoever confirms a request (source, then request): while the command waits for a
    source, no request is held."""
    await add(aconn, "wiki")
    await put(aconn, "queued", needs_person=False)
    async with await psycopg.AsyncConnection.connect(desk.url) as other:
        await other.execute("SELECT 1 FROM sources FOR NO KEY UPDATE")
        running = asyncio.create_task(switch_off(desk))
        async with asyncio.timeout(20):
            while not await desk.rows(WAITING):
                assert not running.done()
                await asyncio.sleep(0.01)
        await other.execute("SELECT 1 FROM operator_requests FOR UPDATE NOWAIT")
        await other.rollback()
    done = await running
    assert (done.names, done.requests) == (["wiki"], 1)


async def test_two_at_once_both_end_well(desk: Desk, aconn: AConn) -> None:
    for number in range(20):
        await add(aconn, f"s{number}")
        await put(aconn, "queued", needs_person=False)
    done = await asyncio.gather(*(switch_off(desk) for _ in range(4)))
    assert sorted(len(each.names) for each in done) == [0, 0, 0, 20]
    assert sorted(each.requests for each in done) == [0, 0, 0, 20]


# --- criterion 6 ----------------------------------------------------------------------------------


async def tables(conn: AConn) -> set[str]:
    cursor = await conn.execute(
        "SELECT c.relname FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n "
        "ON n.oid = c.relnamespace WHERE c.relkind IN ('r', 'p') AND n.nspname = 'public'"
    )
    return {str(row[0]) for row in await cursor.fetchall()}


def not_listed(there: set[str], *listed: dict[str, str]) -> set[str]:
    named = [name for each in listed for name in each]
    assert len(named) == len(set(named))
    return there ^ set(named)


async def test_every_table_of_the_migrations_is_in_the_list(aconn: AConn) -> None:
    there = await tables(aconn)
    assert not_listed(there, SAVED, EMPTIED, NOT_DECIDED) == set()
    assert all(reason.strip() for each in (SAVED, EMPTIED, NOT_DECIDED) for reason in each.values())
    await aconn.execute("CREATE TABLE decided_in_a_later_migration (id int)")
    assert not_listed(await tables(aconn), SAVED, EMPTIED, NOT_DECIDED) == {
        "decided_in_a_later_migration"
    }


async def test_the_six_are_exactly_what_save_reads(
    desk: Desk, aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """By the locks that its transaction holds at the end: every table that a statement read. The
    runs are looked at for the state of a source."""
    await add(aconn, "wiki")
    held: set[str] = set()
    every = si.every

    async def last(conn: AConn) -> Any:
        found = await every(conn)
        cursor = await conn.execute(
            "SELECT c.relname FROM pg_locks l JOIN pg_class c ON c.oid = l.relation "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE l.pid = pg_backend_pid() AND c.relkind = 'r' AND n.nspname = 'public'"
        )
        held.update(str(row[0]) for row in await cursor.fetchall())
        return found

    monkeypatch.setattr(si, "every", last)
    await saved(desk)
    assert held - {"sync_runs"} == set(SAVED)
