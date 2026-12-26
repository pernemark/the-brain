"""The state of a source takes in which credential is stored (``docs/work/M13-41.md`` criteria 1, 3
to 6, 9 and 12), over the console's API on real PostgreSQL with a real directory for credentials.
Barriers and injected bounds; no limit in seconds decides a test. Synthetic data only."""

from __future__ import annotations

import asyncio
import os
from datetime import datetime
from typing import Any
from uuid import UUID

import pytest

from brain.core import source_secrets
from brain.core.secret_refs import Secret
from brain.operations import console_reads
from brain.operations.console_actions import Actions
from tests.core.operator_request_support import ENABLE
from tests.operations.console_support import BlockedListing
from tests.operations.console_write_support import VALUE, Bench, BlockedCall, until
from tests.operations.mcp_write_support import doors
from tests.operations.request_tool_support import requests
from tests.operations.shown_state_support import FOR_B, A, B, Json, held
from tests.operations.test_console_write_leaks import Records, capture
from tests.operations.test_request_answers import waiting
from tests.operations.test_shown_state import (
    CHANGED,
    CRON,
    FOUR,
    approving,
    enabling,
    opened,
    post,
    storing,
    value,
)
from tests.operations.unconfirmed_support import until_a_lock

__all__ = ["capture"]
pytestmark = pytest.mark.anyio
OTHERS = "synthetic-value-of-the-second-operator"
ENTRY_OFF = (409, "credential_entry_off", None)
TWO = {**A, "other_ref": "console:other"}


def to_b(bench: Bench, source: Json) -> tuple[str, str, Json]:
    """The form's own edit: another address."""
    return "PUT", f"/{source['id']}", bench.edit(source, {**source["settings"], "url": B["url"]})


def put_by_hand(bench: Bench, source: Json, field: str, value_: str = OTHERS) -> None:
    """A stored value beside the console's API, for a field that the settings may not name."""
    source_secrets.store(bench.settings, UUID(source["id"]), field, Secret(value_))


def file_of(bench: Bench, source: Json, field: str = "token") -> str:
    (name,) = [each for each in bench.files() if each == f"ui.{UUID(source['id']).hex}.{field}"]
    return str(bench.entered / name)


def times_of(source: Json) -> dict[str, str | None]:
    return {each["name"]: each["stored_at"] for each in source["references"]}


# --- criterion 1: the scene -----------------------------------------------------------------------


@pytest.mark.parametrize("approved", [True, False], ids=["approved before", "not approved"])
@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
async def test_a_value_entered_for_a_does_not_go_to_b(
    bench: Bench, approved: bool, on: bool
) -> None:
    """Mutation: what is stored is no part of the state."""
    source = await opened(bench, approved=approved, on=on)
    await bench.store(source, OTHERS)  # the second operator, for A
    files = held(bench)
    # The first request of the form, and each other one that it could begin with.
    assert await bench.refused(*to_b(bench, source)) == CHANGED
    for name in FOUR:
        assert await bench.refused(*FOUR[name](source)) == CHANGED, name
    assert held(bench) == files
    now = await bench.detail(source)
    assert (now["settings"], now["state"] == "on") == (A, on)
    assert await bench.job_reads(source) == (OTHERS if approved else None)  # for A, as before
    # Loaded anew, it says since when, and the server takes what the person was shown.
    assert times_of(now) != times_of(source)
    now = await bench.ok(*to_b(bench, now))
    assert await bench.job_reads(source) is None
    assert (await bench.send(*approving(now["source"]))).status_code == 200


async def test_a_store_between_the_edit_of_the_form_and_its_approval(bench: Bench) -> None:
    source = await opened(bench)
    mine = (await bench.ok(*to_b(bench, source)))["source"]
    await bench.store(await bench.detail(source), OTHERS)
    assert await bench.refused(*approving(mine)) == CHANGED
    assert await bench.refused(*storing(mine, FOR_B)) == CHANGED
    assert list(held(bench).values()) == [OTHERS]
    assert await bench.job_reads(source) is None


@pytest.mark.parametrize("named", [True, False], ids=["a second field", "one not named yet"])
async def test_a_store_of_another_field(bench: Bench, named: bool) -> None:
    """Mutation: only the fields that the settings name are in the state."""
    source = await bench.store(await bench.add("wiki", TWO if named else A))
    if named:
        await bench.store(source, OTHERS, "other")
    else:
        put_by_hand(bench, source, "other")
    assert await bench.refused(*approving(source)) == CHANGED
    adds = bench.edit(source, {**TWO, "url": B["url"]})
    assert await bench.refused("PUT", f"/{source['id']}", adds) == CHANGED
    assert await bench.rows("SELECT 1 FROM source_secret_bindings") == []


async def test_a_value_that_was_replaced_twice_and_one_with_the_old_text(bench: Bench) -> None:
    """There and back is not the same: nobody can say what happened in between."""
    source = await opened(bench)
    for text in (OTHERS, VALUE):
        await bench.store(await bench.detail(source), text)
    assert list(held(bench).values()) == [VALUE]
    assert await bench.refused(*to_b(bench, source)) == CHANGED
    assert await bench.refused(*enabling(source)) == CHANGED


@pytest.mark.parametrize("first", ["edit", "credential"])
async def test_two_tabs_of_one_person(bench: Bench, first: str) -> None:
    """The second tab has the state from before what the first one did."""
    source = await opened(bench)
    assert (await bench.send(*FOUR[first](source))).status_code == 200
    for name in FOUR:
        assert await bench.refused(*FOUR[name](source)) == CHANGED, name


# --- criterion 3: the value -----------------------------------------------------------------------


async def test_the_state_is_the_same_in_every_answer(bench: Bench) -> None:
    source = await opened(bench)
    number = await waiting(bench, source, [ENABLE])
    seen = {source["source_state"]}
    async with requests(bench, performs=False) as rig:
        for _ in range(2):
            source = await bench.store(source, OTHERS)
            seen.add(source["source_state"])
            assert await value(bench, source) == source["source_state"]
            found = await rig.get(number)
            assert found["source_state"] == source["source_state"]
            assert found["source_detail"]["source_state"] == source["source_state"]
    assert len(seen) == 3


async def test_the_last_nanosecond_of_a_file_counts(bench: Bench) -> None:
    """Mutation: full seconds, or the six digits that are shown."""
    source = await opened(bench)
    second = 1_700_000_000 * 10**9
    found = []
    for time in (second, second + 1, second + 1000):
        os.utime(file_of(bench, source), ns=(time, time))
        now = await bench.detail(source)
        assert now["source_state"] == await value(bench, now)
        found.append((now["source_state"], times_of(now)["console:token"]))
        assert (await bench.send(*storing(now, " "))).status_code == 422  # it is not `changed`
    assert len({state for state, _ in found}) == 3
    assert [time for _, time in found] == [
        "2023-11-14T22:13:20.000000Z",
        "2023-11-14T22:13:20.000000Z",
        "2023-11-14T22:13:20.000001Z",
    ]


async def test_no_directory_is_nothing_stored_and_one_that_cannot_be_read_is_not(
    bench: Bench,
) -> None:
    """Mutation: a directory that cannot be read counts as nothing stored."""
    source = await bench.add("wiki", {"url": A["url"]})  # no credential at all
    for name, there in (("unset", None), ("absent", bench.entered / "absent")):
        other = bench.rebuilt(source_secrets_dir=there)
        found = await other.detail(source)
        # Whoever is shown the same mark goes on: ordinary work needs no directory.
        assert (await other.edited(found, {"url": B["url"]}))["settings"] == {"url": B["url"]}
        source = await bench.edited(await bench.detail(source), {"url": A["url"]})
        now = await other.detail(source)
        assert (now["source_state"] == source["source_state"]) is (name == "unset")
        # The view of the one that can read it, at the one that cannot.
        answer = await other.send(*to_b(other, source))
        assert (answer.status_code == 200) is (name == "unset")
        source = await bench.edited(await bench.detail(source), {"url": A["url"]})


# --- criterion 4: a later time --------------------------------------------------------------------


async def test_a_clock_that_was_put_back_gives_no_old_state(bench: Bench) -> None:
    source = await opened(bench)
    ahead = os.stat(file_of(bench, source)).st_mtime_ns + 3600 * 10**9
    os.utime(file_of(bench, source), ns=(ahead, ahead))
    source = await bench.detail(source)
    stored = await bench.store(source, OTHERS)
    before, after = times_of(source)["console:token"], times_of(stored)["console:token"]
    assert before is not None
    assert after is not None
    assert before < after
    assert await bench.refused(*to_b(bench, source)) == CHANGED


# --- criterion 5: under the lock ------------------------------------------------------------------


async def test_what_is_stored_is_listed_while_no_store_can_come_between(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await opened(bench, approved=False)
    other = bench.rebuilt()  # with a thread of its own in the directory
    blocked = BlockedListing(monkeypatch)
    monkeypatch.setattr(console_reads, "locked_timeout_seconds", 60.0)
    approval = asyncio.create_task(bench.send(*approving(source)))
    await until(blocked.entered.is_set)
    store = asyncio.create_task(other.send(*storing(source, OTHERS)))
    await until_a_lock(bench.conn)
    assert list(held(bench).values()) == [VALUE]
    blocked.release()
    assert (await approval).status_code == 200
    # It was shown the state from before the approval.
    assert (await store).json()["error"]["code"] == "changed"
    assert await bench.job_reads(source) == VALUE


@pytest.mark.parametrize("name", ["edit", "approve", "enable"])
async def test_a_store_that_commits_while_a_request_waits_for_the_row(
    bench: Bench, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: compared with what was read before the lock."""
    source = await opened(bench)
    blocked = BlockedCall(monkeypatch, "rename")
    store = asyncio.create_task(bench.rebuilt().send(*storing(source, OTHERS)))
    await until(blocked.entered.is_set)
    request = asyncio.create_task(bench.send(*FOUR[name](source)))
    await until_a_lock(bench.conn)
    blocked.release()
    assert (await store).status_code == 200
    assert (await request).json()["error"]["code"] == "changed"
    now = await bench.detail(source)
    assert (now["state"], now["schedule"]) == (source["state"], source["schedule"])


async def test_a_volume_that_hangs_holds_the_row_no_longer_than_the_bound(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await opened(bench)
    on = await bench.approve(await bench.store(await bench.add("other", A)))
    on = await post(bench, on, "enable")
    before = await bench.everything()
    blocked = BlockedListing(monkeypatch)
    try:
        monkeypatch.setattr(console_reads, "locked_timeout_seconds", 0.05)
        monkeypatch.setattr(console_reads, "directory_timeout_seconds", 0.05)
        assert await bench.refused(*approving(source)) == ENTRY_OFF
        assert await bench.refused(*storing(source)) == ENTRY_OFF
        assert await bench.refused(*to_b(bench, source)) == CHANGED
        assert await bench.refused(*enabling(source)) == CHANGED
        assert await bench.everything() == before
        # Nobody approves unseen, whatever state he was shown.
        blind = await bench.detail(source)
        assert await bench.refused(*approving(blind)) == ENTRY_OFF
        # A stop never waits for the volume: with a bound of a minute it would hang here.
        monkeypatch.setattr(console_reads, "locked_timeout_seconds", 60.0)
        for each, action in ((on, "disable"), (on, "unapprove")):
            assert (await bench.send("POST", f"/{each['id']}/{action}", {})).status_code == 200
        assert (await bench.send("DELETE", f"/{on['id']}")).status_code == 200
    finally:
        blocked.release()


async def test_an_answer_has_nothing_from_after_its_own_transaction(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: the directory is read after the transaction, and the form would be renewed with
    the state that the second operator's store has left."""
    source = await opened(bench)
    real = Actions.write

    async def then_somebody_stores(self: Actions, *args: Any, **kwargs: Any) -> Any:
        done = await real(self, *args, **kwargs)
        monkeypatch.setattr(Actions, "write", real)
        await bench.store(await bench.detail(source), OTHERS)
        return done

    monkeypatch.setattr(Actions, "write", then_somebody_stores)
    mine = (await bench.ok(*to_b(bench, source)))["source"]
    assert times_of(mine) == times_of(source)
    assert mine["source_state"] != (await bench.detail(source))["source_state"]
    assert await bench.refused(*approving(mine)) == CHANGED
    assert await bench.job_reads(source) is None


# --- criterion 6: ordinary work -------------------------------------------------------------------


async def test_a_form_goes_on_from_its_own_answers(bench: Bench) -> None:
    source = await bench.add("wiki", TWO)
    for text in ("first", "again"):  # both entered, and both entered again
        for field in ("token", "other"):
            source = await bench.store(source, text, field)
        source = await bench.approve(source)
    source = await post(bench, source, "enable")
    source = await bench.edited(source, {**TWO, "space": "another"})
    source = await bench.approve(source)
    source = await bench.edited(source, {**TWO, "url": B["url"]}, schedule=CRON)
    source = await bench.approve(await bench.store(source, FOR_B))
    assert (source["state"], source["credential_state"]) == ("on", "ready")
    assert await bench.job_reads(source) == FOR_B


async def test_a_store_whose_answer_was_lost_is_changed_when_it_is_sent_again(
    bench: Bench,
) -> None:
    source = await opened(bench)
    assert (await bench.send(*storing(source, OTHERS))).status_code == 200  # nobody read it
    assert await bench.refused(*storing(source, OTHERS)) == CHANGED
    found = await bench.store(await bench.detail(source), OTHERS)
    assert found["credential_state"] == "ready"


# --- criterion 9: since when ----------------------------------------------------------------------


async def test_stored_at_is_the_time_of_the_file(bench: Bench) -> None:
    """The cases of ``docs/work/M13-39.md`` criterion 10, in the source and in a request."""
    source = await bench.add("wiki", {**TWO, "embed_token_ref": "mounted"})
    names = ("console:other", "console:token", "mounted")
    assert times_of(source) == dict.fromkeys(names)
    number = await waiting(bench, source, [ENABLE])
    async with requests(bench, performs=False) as rig:

        async def told() -> dict[str, str | None]:
            found = times_of(await bench.detail(source))
            asked = (await rig.get(number))["credentials"]
            assert {each["name"]: each["stored_at"] for each in asked} == found
            async with doors(bench) as both:  # and over MCP
                given = await both.one("get_source", source)
                assert times_of(given["source"]) == found
            return found

        source = await bench.store(source)
        first = await told()
        assert first == times_of(source)
        ns = os.stat(file_of(bench, source)).st_mtime_ns
        assert first["console:token"] is not None
        whole = datetime.fromisoformat(first["console:token"])
        assert whole.microsecond == ns // 1000 % 10**6
        assert (first["console:other"], first["mounted"]) == (None, None)
        # Replaced: a later one. By hand, with a time of its own. Taken away: none.
        source = await bench.store(source, OTHERS)
        second = await told()
        assert second["console:token"] is not None
        assert second["console:token"] > first["console:token"]
        put_by_hand(bench, source, "other")
        path = file_of(bench, source, "other")
        shown = []
        for last in (1000, 2000):
            os.utime(path, ns=(last, last))
            shown.append((await told())["console:other"])
        assert shown == ["1970-01-01T00:00:00.000001Z", "1970-01-01T00:00:00.000002Z"]
        os.unlink(path)
        assert await told() == second


# --- criterion 12: the records --------------------------------------------------------------------


async def test_the_times_and_the_value_are_in_no_record(bench: Bench, capture: Records) -> None:
    source = await opened(bench)
    seen = [source]
    source = await bench.store(source, OTHERS)
    seen.append(source)
    await bench.send(*to_b(bench, seen[0]))
    ns = os.stat(file_of(bench, source)).st_mtime_ns
    values = [str(ns), str(ns // 1000), OTHERS, VALUE, *(each["source_state"] for each in seen)]
    values += [str(times_of(each)["console:token"]) for each in seen]
    texts = " ".join(capture.texts)
    assert "source credential stored" in texts  # the control
    assert [each for each in values if each in texts] == []
