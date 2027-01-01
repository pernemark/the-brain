"""A client asks for a connection test, looks how it went, and takes a request back
(``docs/work/M13-29.md`` criteria 1 to 3, 8 to 10): over the tools, on real PostgreSQL and a real
directory for credentials. Synthetic data only."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.config import Settings
from brain.core import operator_request_policy as steps_policy
from brain.core.connector_api import ConnectorError, Source
from brain.operations import runner_steps
from brain.operations.operator_access import MCP_NAME
from brain.operations.request_steps import RequestSteps
from brain.operations.request_writes import CARRIED_OUT
from brain.operations.test_place import Place
from brain.worker import request_steps
from tests.core.operator_request_support import TEST, insert, one, put
from tests.mcp.support import LEGACY, MODERN
from tests.operations.console_write_support import VALUE
from tests.operations.request_tool_support import (
    REQUESTS,
    Bench,
    Gate,
    Json,
    Rig,
    put_ended,
    requests,
)
from tests.operations.support import UNAVAILABLE_BODY
from tests.operations.test_console_unreadable import FORM, spoil
from tests.operations.unconfirmed_support import insert as insert_source
from tests.operations.unconfirmed_support import marked

pytestmark = pytest.mark.anyio

ENTERED = {"credential_ref": "console:token", "base_url": "https://wiki.example.org"}
COLUMNS = ["number", "state", "channel", "asked_by", "needs_person", "performer", "decided_by"]


def fill(bench: Bench) -> None:
    for name in ("one", "two"):
        bench.backend.add(name, f"docs/{name}.txt", b"12345", principals=["public"])


async def asked_row(rig: Rig, number: int) -> Json:
    found = await rig.stored(number)
    return {key: found[key] for key in COLUMNS}


# --- criterion 1 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [MODERN, LEGACY])
@pytest.mark.parametrize("state", ["on", "off", "ready", "no credential"])
async def test_a_client_tests_a_source(bench: Bench, state: str, mode: str) -> None:
    fill(bench)
    if state == "no credential":
        source = await bench.add("wiki", {"base_url": "https://wiki.example.org"})
    else:
        source = await bench.ready("wiki", ENTERED, on=state != "ready")
    if state == "off":
        await bench.post(source, "disable")
    async with requests(bench) as rig:
        given = rig.about(source, sample=1, timeout_seconds=60)
        told = await rig.tool("test_source", mode=mode, **given)
        assert not told.error, told.text
        answer = json.loads(told.text)
        number = answer["request"]["number"]
        assert set(answer) == {"now", "request", "message"}  # a number, and never a result
        assert answer["message"] == f"Request {number} is in the queue and will be carried out."
        assert answer["request"]["actions"] == ["test"]
        assert answer["request"]["source"]["id"] == source["id"]
        found = await rig.ended(number)
        assert await asked_row(rig, number) == {
            **{"number": number, "state": "done", "channel": "mcp", "asked_by": MCP_NAME},
            **{"needs_person": False, "performer": "console", "decided_by": None},
        }
    assert found["steps"] == [{"action": "test", "sample": 1, "timeout_seconds": 60}]
    assert (found["actions"], found["settings_digest"]) == (["test"], source["settings_digest"])
    (step,) = found["result"]["steps"]
    assert (step["outcome"], step["code"], step["report"]["passed"]) == ("done", None, True)
    assert step["report"]["sampled"] == 1
    # The connector worked for one source, with the address and the credential of the digest.
    (used,) = bench.connector.sources
    assert (str(used.id), used.config["base_url"]) == (source["id"], "https://wiki.example.org")
    assert bench.connector.read == ([] if state == "no credential" else [VALUE])


async def test_a_test_that_failed_has_its_report(bench: Bench) -> None:
    source = await bench.add("wiki", {})

    async def fails(_: Source) -> None:
        raise ConnectorError("canary")

    bench.connector.hook = fails
    async with requests(bench) as rig:
        number = await rig.ask(source)
        found = await rig.ended(number)
    assert (found["state"], found["failed_code"]) == ("failed", "test_failed")
    assert found["steps"] == [TEST]  # with the defaults of the contract
    (step,) = found["result"]["steps"]
    assert (step["outcome"], step["code"]) == ("failed", "test_failed")
    report = step["report"]
    assert (report["passed"], report["failed_call"], report["failed_code"]) == (
        *(False, "discover", "connector-error"),
    )


async def test_the_performer_waits_for_nothing_after_an_ask(bench: Bench) -> None:
    """It rests, and no time passes in this test: the ask wakes it."""
    source = await bench.add("wiki", {})
    async with requests(bench) as rig:
        await rig.idle()
        assert await rig.outcome(await rig.ask(source)) == ("done", None, [("done", None)])
        await rig.idle()
        # One that another process stored is found after the next rest.
        number = await put(
            bench.conn, "queued", needs_person=False, steps=[TEST], source_id=UUID(source["id"])
        )
        rig.time.go_on(30)
        assert (await rig.outcome(number))[1] == "changed"  # the row's digest is a made-up one


# --- criterion 2 ----------------------------------------------------------------------------------

STEPS: dict[str, Json] = {
    "credentials": {"fields": ["token"]},
    "approve": {"references": ["console:token"]},
    "test": {},
    "enable": {},
    "edit": {"settings": {}, "schedule": None, "reconcile_schedule": None},
    "remove": {},
    "retire": {"collection": "A"},
    "reinstate": {"collection": "A"},
    "operator_add": {"name": "other"},
    "operator_enable": {"name": "other"},
    "operator_disable": {"name": "other"},
    "identity_add": {"name": "other"},
    "identity_enable": {"name": "other", "expected_digest": "0" * 64},
    "identity_set_sources": {"name": "other", "expected_digest": "0" * 64, "sources": []},
    "identity_set_principals": {"name": "other", "expected_digest": "0" * 64, "principals": []},
    "reindex": {},
    "check_index": {},
    "rebuild_index": {},
    "count_purge": {},
    "purge": {},
    "check_content_store": {},
    "ensure_bucket": {},
    "count_revisions": {"source": "00000000-0000-4000-8000-00000000000a", "item": "a/b.md"},
    "remove_revisions": {
        **{"source": "00000000-0000-4000-8000-00000000000a", "item": "a/b.md"},
        **{"revisions": None, "expected_digest": "0" * 64},
    },
    "repair_content_store": {"allow_missing": True, "allow_unknown": False},
}


def test_every_action_of_the_table_is_tried() -> None:
    assert set(STEPS) == set(steps_policy.ACTIONS) == CARRIED_OUT


def test_what_can_be_asked_for_has_a_part_in_a_process() -> None:
    """The console's part, the worker's and the request runner's together: nothing is stored that
    none of them carries out."""
    console = RequestSteps(Settings(), None, None, Place(), None).actions  # type: ignore[arg-type]
    parts = [set(console), set(request_steps.ACTIONS), set(runner_steps.ACTIONS)]
    assert set().union(*parts) == CARRIED_OUT
    assert sum(len(each) for each in parts) == len(CARRIED_OUT)


async def test_what_nobody_carries_out_is_refused(bench: Bench) -> None:
    """Nothing is stored, no connector is built, and the mark of a source stays."""
    source = await bench.ready("wiki", ENTERED, on=True)
    draft = await insert_source(bench.conn, "draft", bench.type, {})
    fresh = await bench.detail({"id": str(draft)})
    assert fresh["unconfirmed"] is True
    async with requests(bench) as rig:
        for action, arguments in STEPS.items():
            if action in CARRIED_OUT - {"test"}:
                continue  # those are asked for in ``test_setup_steps.py``
            own = {"action": action, **arguments}
            about_nothing = {"source": None, "expected_digest": None}
            for about in (rig.about(source), rig.about(fresh), about_nothing):
                for steps in ([own], [own, TEST], [TEST, own]):
                    if steps == [own] and action == "test" and about["source"] is not None:
                        continue  # that of the draft waits for a person (M13-18)
                    body = json.dumps({**about, "steps": steps}).encode()
                    status, error = await rig.asked(body)
                    field = "source" if about["source"] is None and steps == [own] else "steps"
                    if action != "test":
                        field = "steps"
                    assert (status, error["code"], error["field"]) == (422, "invalid", field), steps
        assert await rig.rows() == 0
    assert bench.connector.sources == []
    assert await marked(bench.conn, draft)


# --- criterion 3 ----------------------------------------------------------------------------------


_TEST: Json = {"action": "test"}
WRONG_STEPS: list[Any] = [
    *(None, {}, "test", [], [_TEST, _TEST], [_TEST] * 5, ["test"], [None], [{}]),
    *([{"action": "Test"}], [{"action": 1}], [{**_TEST, "extra": 1}], [{"sample": 1}]),
    *([{**_TEST, "sample": n}] for n in (0, 21, -1, 1.0, "1", True, None, 10**30)),
    *([{**_TEST, "timeout_seconds": n}] for n in (0, 901, 1.5, "1", False, None)),
]


async def test_a_body_that_is_not_of_the_contract(bench: Bench) -> None:
    source = await bench.add("wiki", {})
    good: Json = {**Rig.about(source), "steps": [{"action": "test"}]}
    text = json.dumps(good)
    test = {"action": "test"}
    cases: list[tuple[bytes, str | None]] = [
        *((json.dumps({k: v for k, v in good.items() if k != key}).encode(), None) for key in good),
        *(
            (json.dumps({**good, key: value}).encode(), None)
            for key, value in {
                **{"channel": "console", "asked_by": "operator", "needs_person": False},
                **{"performer": "console", "unconfirmed": False, "note": 1},
            }.items()
        ),
        *((text[:-1].encode() + b", " + each, None) for each in (b'"steps": []}', b'"source": 1}')),
        *((each, None) for each in (b"", b"[]", b"null", b"{", b'"x"', text.encode("utf-16"))),
        (text.replace('"test"', '"\xff"').encode("latin-1"), None),
        (text.replace('"test"', '"test", "sample": NaN').encode(), None),
        (b"[" * 200_000, None),
        # A key twice inside a step: two readers could take different values.
        (text.replace('"test"', '"test", "sample": 1, "sample": 20').encode(), None),
        (text.replace('"test"', '"enable", "action": "test"').encode(), None),
        *((json.dumps({**good, "source": each}).encode(), "source") for each in (1, "x", "")),
        (json.dumps({**good, "source": source["id"].upper()}).encode(), "source"),
        (json.dumps({**good, "source": None}).encode(), "source"),
        *(
            (json.dumps({**good, "expected_digest": each}).encode(), "expected_digest")
            for each in (None, 1, ["x"])
        ),
        *((json.dumps({**good, "steps": steps}).encode(), "steps") for steps in WRONG_STEPS),
    ]
    async with requests(bench, performs=False) as rig:
        for body, field in cases:
            status, error = await rig.asked(body)
            assert (status, error["code"], error["field"]) == (422, "invalid", field), body[:200]
        assert await rig.rows() == 0
        for edge in ({"sample": 1, "timeout_seconds": 900}, {"sample": 20, "timeout_seconds": 1}):
            status, line = await rig.asked(
                json.dumps({**good, "steps": [{**test, **edge}]}).encode()
            )
            assert status == 201
            found = await rig.get(line["request"]["number"])
            assert found["steps"] == [{**test, **edge}]
            await rig.update(
                found["number"],
                "state = 'running', started_at = now(), lease_until = now() + interval '5 minutes'",
            )
            await rig.update(found["number"], "state = 'done', finished_at = now()")


async def test_the_size_of_a_body(bench: Bench) -> None:
    source = await bench.add("wiki", {})
    good = json.dumps({**Rig.about(source), "steps": [{"action": "test"}]}).encode()
    waits = await put(bench.conn, "waiting", source_id=UUID(source["id"]))
    async with requests(bench, performs=False) as rig:
        limit = 256 * 1024
        status, error = await rig.asked(good + b" " * (limit + 1 - len(good)))
        assert (status, error["code"]) == (413, "too_large")
        withdraw = f"{REQUESTS}/{waits}/withdraw"
        status, body = await rig.through("POST", withdraw, b"{}" + b" " * 4095)
        assert (status, json.loads(body)["error"]["code"]) == (413, "too_large")
        for wrong in (b"", b"[]", b'{"a": 1}', b"null"):
            status, body = await rig.through("POST", withdraw, wrong)
            assert (status, json.loads(body)["error"]["code"]) == (422, "invalid")
        assert (await rig.asked(good + b" " * (limit - len(good))))[0] == 201
        assert (await rig.through("POST", withdraw, b"{}" + b" " * 4094))[0] == 200


async def test_the_arguments_of_a_test_are_optional(bench: Bench) -> None:
    source = await bench.add("wiki", {})
    async with requests(bench, performs=False) as rig:
        number = await rig.ask(source, sample=20)
        assert (await rig.get(number))["steps"] == [{**TEST, "sample": 20}]


async def test_a_source_that_is_not_there_or_other_than_it_was(bench: Bench) -> None:
    source = await bench.ready("wiki", ENTERED)
    gone = await bench.add("gone", {})
    await bench.ok("DELETE", f"/{gone['id']}")
    async with requests(bench) as rig:
        for given, code, field in (
            ({**rig.about(source), "source": str(uuid4())}, "not_found", "source"),
            (rig.about(gone), "removed", None),
            ({**rig.about(source), "expected_digest": "0" * 64}, "changed", None),
            ({**rig.about(source), "expected_digest": ""}, "changed", None),
        ):
            error = await rig.refused("test_source", **given)
            assert (error["code"], error["field"]) == (code, field)
            assert (error["number"], error["retry_after"]) == (None, None)
        # The schedule is a part of the digest too.
        await bench.edited(source, ENTERED, schedule="0 * * * *")
        assert (await rig.refused("test_source", **rig.about(source)))["code"] == "changed"
    assert bench.connector.sources == []


@FORM
@pytest.mark.parametrize("removed", [False, True])
async def test_settings_that_cannot_be_read_are_those_of_no_digest(
    bench: Bench, form: str, removed: bool
) -> None:
    source = await bench.add("wiki", {})
    async with requests(bench) as rig:
        if removed:
            await bench.ok("DELETE", f"/{source['id']}")
        await spoil(bench, source, form)
        error = await rig.refused("test_source", **rig.about(source))
        assert error["code"] == ("removed" if removed else "changed")
        assert "7777" not in json.dumps(error)


async def test_a_database_that_does_not_answer(bench: Bench) -> None:
    source = await bench.add("wiki", {})
    async with requests(bench, performs=False) as rig:
        await bench.conn.execute("ALTER TABLE operator_requests RENAME TO away")
        for name, given in (
            ("test_source", rig.about(source)),
            ("list_requests", {}),
            ("get_request", {"number": 1}),
            ("withdraw_request", {"number": 1}),
        ):
            told = await rig.tool(name, **given)
            assert (told.error, told.text) == (True, "unavailable")
        answer = await rig.page("GET", REQUESTS)
        assert (answer.status_code, answer.content) == (503, UNAVAILABLE_BODY)


# --- criterion 9: withdrawing ---------------------------------------------------------------------


async def test_a_waiting_request_is_withdrawn_by_the_one_who_asked(bench: Bench) -> None:
    source = UUID((await bench.add("wiki", {}))["id"])
    mine = await put(bench.conn, "waiting", source_id=source)
    others = await put(bench.conn, "waiting", source_id=source, asked_by="another")
    async with requests(bench) as rig:
        found = await rig.ok("withdraw_request", number=mine)
        assert found["message"] == f"Request {mine} was withdrawn. Nothing was done."
        assert found["request"]["state"] == "withdrawn"
        assert found["request"]["source"]["id"] == str(source)
        assert (await rig.stored(mine))["state"] == "withdrawn"
        assert (await rig.refused("withdraw_request", number=mine))["code"] == "already_decided"
        assert (await rig.refused("withdraw_request", number=others))["code"] == "not_yours"
        assert (await rig.refused("withdraw_request", number=others + 1))["code"] == "not_found"


@pytest.mark.parametrize(
    ("state", "code"),
    [
        *((each, "already_decided") for each in ("queued", "running", "done", "failed", "lost")),
        *(("rejected", "already_decided"), ("expired", "expired"), ("too old", "expired")),
    ],
)
async def test_what_does_not_wait_is_not_withdrawn(bench: Bench, state: str, code: str) -> None:
    source = UUID((await bench.add("wiki", {}))["id"])
    async with requests(bench, performs=False) as rig:
        for by in (MCP_NAME, "another"):  # who asked for it does not matter any more
            number = await put(bench.conn, state, source_id=source, asked_by=by)
            assert (await rig.refused("withdraw_request", number=number))["code"] == code


async def test_nobody_asks_or_withdraws_through_the_console(bench: Bench) -> None:
    """403 before a byte of the body is read; what is not there is a 404."""
    source = await bench.add("wiki", {})
    number = await put(bench.conn, "waiting", source_id=UUID(source["id"]))
    body = json.dumps({**Rig.about(source), "steps": [{"action": "test"}]}).encode()
    async with requests(bench, performs=False) as rig:
        before = await bench.everything()
        for path in (REQUESTS, f"{REQUESTS}/{number}/withdraw"):
            status, read = await unread(rig, path, body)
            assert (status, read) == (403, 0), path
        for path in ("/confirm/", "/reject/", "", "/withdraw/", "/nope"):
            answer = await rig.page("POST", f"{REQUESTS}/{number}{path}", b"{}")
            assert answer.status_code == 404
            assert answer.json()["error"]["code"] == "not_found"
            refused = await rig.through("POST", f"{REQUESTS}/{number}{path}", b"{}")
            assert refused == (403, b'{"detail":"forbidden"}'), path
        assert await bench.everything() == before
        for path in (REQUESTS, f"{REQUESTS}/{number}"):  # either may look
            assert (await rig.page("GET", path)).status_code == 200
            assert (await rig.through("GET", path))[0] == 200


async def unread(rig: Rig, path: str, body: bytes) -> tuple[int, int]:
    """The status of a request with the console's token, and how often its body was asked for."""
    asked, statuses = 0, []

    async def receive() -> Any:
        nonlocal asked
        asked += 1
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message: Any) -> None:
        if message["type"] == "http.response.start":
            statuses.append(message["status"])

    token = rig.bench.console.token().encode()
    scope = {
        **{"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST"},
        **{"scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b""},
        **{"root_path": "", "server": ("test", 80), "client": ("198.51.100.7", 1)},
        "headers": [(b"authorization", b"Bearer " + token), (b"host", b"test")],
    }
    await rig.server.app(scope, receive, send)
    (status,) = statuses
    return status, asked


@pytest.mark.parametrize(
    "number", ["0", "01", "-1", "x", "1x", " 1", "1" * 19, "1/", "%31", "1.0", "\u0661"]
)
async def test_a_path_that_names_no_request(bench: Bench, number: str) -> None:
    assert await put_ended(bench.conn, "done") == 1
    async with requests(bench, performs=False) as rig:
        for path in (number, "2"):
            answer = await rig.page("GET", f"{REQUESTS}/{path}")
            if number == "%31" and path == number:
                assert answer.status_code == 200  # it is the number 1
                continue
            assert (answer.status_code, answer.json()["error"]["code"]) == (404, "not_found")
        assert (await rig.page("GET", f"{REQUESTS}/1?x=1")).status_code == 422


# --- criterion 10: the bounds ---------------------------------------------------------------------


async def test_one_unfinished_test_for_each_source(bench: Bench) -> None:
    first, second = await bench.add("one", {}), await bench.add("two", {})
    gate = Gate()
    bench.connector.hook = gate
    async with requests(bench) as rig:
        number = await rig.ask(first)
        for _ in range(2):  # in the queue or already at work, and then at work
            error = await rig.error("test_source", **rig.about(first))
            assert (error["code"], error["number"]) == ("already_waiting", number)
            assert error["retry_after"] is None
            await gate.reached()
        other = await rig.ask(second)
        gate.go.set()
        assert (await rig.outcome(number))[0] == (await rig.outcome(other))[0] == "done"
        assert await rig.ask(first) > other


async def test_thirty_requests_in_an_hour(bench: Bench) -> None:
    source = await bench.add("wiki", {})
    for minutes in range(1, 31):
        await put(
            bench.conn,
            "done",
            needs_person=False,
            steps=[TEST],
            source_id=UUID(source["id"]),
            asked=f"{minutes} minutes",
        )
    async with requests(bench) as rig:
        error = await rig.refused("test_source", **rig.about(source))
        assert (error["code"], error["number"]) == ("too_many_requests", None)
        assert 29 * 60 < error["retry_after"] <= 30 * 60
    ((oldest,),) = await bench.rows("SELECT min(number) FROM operator_requests")
    await bench.conn.execute("ALTER TABLE operator_requests DISABLE TRIGGER ALL")
    await bench.rows(
        "UPDATE operator_requests SET asked_at = asked_at - interval '1 hour', "
        "expires_at = expires_at - interval '1 hour' WHERE number = %s",
        oldest,
    )
    await bench.conn.execute("ALTER TABLE operator_requests ENABLE TRIGGER ALL")
    async with requests(bench) as rig:
        assert (await rig.outcome(await rig.ask(source)))[0] == "done"


async def test_two_clients_at_once_ask_for_the_same(bench: Bench) -> None:
    source = await bench.add("wiki", {})
    async with requests(bench, performs=False, turns=False) as rig:
        told = await asyncio.gather(
            *(rig.server.call("test_source", rig.about(source)) for _ in range(4))
        )
        assert sorted(each.error for each in told) == [False, True, True, True]
        codes = {json.loads(each.text)["error"]["code"] for each in told if each.error}
        assert codes == {"already_waiting"}
        assert await rig.rows() == 1


async def test_an_ask_waits_for_the_source_and_not_the_other_way(bench: Bench) -> None:
    """The lock order: the row of the source first. An edit under way ends before the ask looks."""
    source = await bench.add("wiki", {})
    async with requests(bench, performs=False) as rig:
        other = await bench.connection()
        async with other, other.transaction():
            await other.execute(
                "SELECT 1 FROM sources WHERE id = %s FOR NO KEY UPDATE", (source["id"],)
            )
            asking = asyncio.create_task(rig.tool("test_source", **rig.about(source)))
            waiting = "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
            async with asyncio.timeout(30):
                while await one(bench.conn, waiting) == 0:
                    await asyncio.sleep(0.01)
            # Whatever else it needs is free: another request is stored meanwhile.
            await insert(
                other, needs_person=False, steps=[{"action": "check_index"}], performer="worker"
            )
            await other.execute(
                "UPDATE sources SET schedule = '0 * * * *' WHERE id = %s", (source["id"],)
            )
        told = await asking
        assert json.loads(told.text)["error"]["code"] == "changed"
