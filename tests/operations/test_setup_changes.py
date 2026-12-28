"""What happens between the confirmation of a setup and its steps (``docs/work/M13-39.md``
criteria 5, 7, 8 and 9): a change or a removal before each step, a refusal at each step, who may
still act, and a process or a lease that ends between two steps. Barriers, not times. Real
PostgreSQL and a real directory for credentials. Synthetic data only."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import pytest

from brain.core.connector_api import ConnectorError, Source
from brain.operations import request_steps_setup
from tests.core.operator_request_support import TEST as FULL_TEST
from tests.core.operator_request_support import put, update
from tests.operations.request_tool_support import Bench, Json, Rig, requests, until
from tests.operations.setup_support import (
    APPROVE,
    APPROVE_MOUNTED,
    CREDENTIALS,
    DONE,
    ENABLE,
    MOUNTED,
    NOT_STARTED,
    TEST,
    A,
    B,
    before,
    confirmed,
    failed,
    hold,
    mount,
    state_of,
)
from tests.operations.support import OPERATOR, operator
from tests.operations.test_request_confirm import draft
from tests.operations.test_request_performer import about, away, until_ended
from tests.operations.unconfirmed_support import marked

pytestmark = pytest.mark.anyio

STEPS = ("credentials", "approve", "test", "enable")


async def person_edits(bench: Bench, source: Json) -> None:
    await bench.edited(source, B)


async def removes(bench: Bench, source: Json) -> None:
    await bench.ok("DELETE", f"/{source['id']}")


def reached(steps: list[str], action: str, code: str) -> list[tuple[str, Any]]:
    index = steps.index(action)
    return [DONE] * index + [failed(code)] + [NOT_STARTED] * (len(steps) - index - 1)


# --- criterion 5: a change before each step -------------------------------------------------------


@pytest.mark.parametrize("action", STEPS)
async def test_settings_changed_before_a_step(bench: Bench, action: str) -> None:
    async with requests(bench) as rig:
        source = await draft(rig, config=A)

        async def change() -> None:
            await person_edits(bench, await bench.detail(source))

        before(rig, action, change)
        number = await confirmed(rig, source)
        state, code, steps = await rig.outcome(number)
    assert (state, code) == ("failed", "changed")
    assert steps == reached(list(STEPS), action, "changed")
    assert (await state_of(bench, source))[0] is False
    assert len(bench.connector.sources) == (1 if action == "enable" else 0)


@pytest.mark.parametrize("action", STEPS[1:])
async def test_a_schedule_changed_by_a_client_before_a_step(bench: Bench, action: str) -> None:
    mount(bench)
    async with requests(bench) as rig:
        source = await draft(rig, config=MOUNTED)

        async def change() -> None:
            body = bench.edit_by_a_client(source, MOUNTED, schedule="0 * * * *")
            await rig.both.ok("edit_source", source=source["id"], **body)

        before(rig, action, change)
        number = await confirmed(rig, source, APPROVE_MOUNTED, TEST, ENABLE)
        state, code, steps = await rig.outcome(number)
    assert (state, code) == ("failed", "changed")
    assert steps == reached(list(STEPS[1:]), action, "changed")
    assert (await state_of(bench, source))[0] is False
    assert len(bench.connector.sources) == (1 if action == "enable" else 0)


@pytest.mark.parametrize("action", STEPS)
async def test_a_source_removed_before_a_step(bench: Bench, action: str) -> None:
    async with requests(bench) as rig:
        source = await draft(rig, config=A)

        async def change() -> None:
            await removes(bench, source)

        before(rig, action, change)
        number = await confirmed(rig, source)
        state, code, steps = await rig.outcome(number)
    assert (state, code) == ("failed", "removed")
    index = STEPS.index(action)
    assert steps[:index] == [DONE] * index
    assert steps[index + 1 :] == [NOT_STARTED] * (len(STEPS) - index - 1)
    assert steps[index][0] != "done"
    assert await bench.rows("SELECT 1 FROM source_secret_bindings") == []
    assert len(bench.connector.sources) == (1 if action == "enable" else 0)


async def test_a_name_that_became_the_platforms_own(bench: Bench) -> None:
    mount(bench)
    async with requests(bench, performs=False) as rig:
        source = await draft(rig, config=MOUNTED)
        number = await confirmed(rig, source, APPROVE_MOUNTED, ENABLE)
    async with requests(bench.rebuilt(embeddings_credential_ref="mounted")) as rig:
        found = await rig.outcome(number)
    assert found == ("failed", "invalid", [failed("invalid"), NOT_STARTED])
    assert await state_of(bench, source) == (False, False)


@pytest.mark.parametrize("channel", ["mcp", "console"])
@pytest.mark.parametrize("step", [CREDENTIALS, APPROVE, FULL_TEST, ENABLE], ids=STEPS)
async def test_no_step_runs_on_an_unconfirmed_source(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, step: Json, channel: str
) -> None:
    """A row that somebody put by hand: nothing confirmed the source, so nothing is done."""
    async with requests(bench, performs=False) as rig:
        source = await draft(rig, config=A)
    number = await put(
        bench.conn,
        "waiting",
        channel=channel,
        **about(source, needs_person=True, steps=[step]),
    )
    await update(
        bench.conn,
        number,
        "state = 'queued', decided_by = %s, decided_at = now()",
        OPERATOR,
    )
    opened: list[object] = []

    def read(*arguments: object) -> str:
        opened.append(arguments)
        return ""

    monkeypatch.setattr("brain.core.secret_refs.read_source_secret_file", read)
    async with requests(bench) as rig:
        assert await rig.outcome(number) == ("failed", "changed", [failed("changed")])
    assert (opened, bench.connector.sources, bench.files()) == ([], [], [])
    assert await state_of(bench, source) == (False, False)
    assert await marked(bench.conn, UUID(source["id"]))


# --- criterion 7: a refusal at each step ----------------------------------------------------------


Change = Callable[[Bench, Rig, Json], Awaitable[None]]


async def forgotten(bench: Bench, rig: Rig, source: Json) -> None:
    for name in bench.files():
        (bench.entered / name).unlink()


async def storing(writes: Any) -> None:
    writes.under_way = lambda _: True


REFUSALS: dict[str, tuple[str, Change | None, str]] = {
    "the credential is gone before credentials": ("credentials", forgotten, "not_ready"),
    "the credential is gone before test": ("test", forgotten, "test_failed"),
    "the credential is gone before enable": ("enable", forgotten, "not_ready"),
    "a credential is being stored": ("approve", None, "not_ready"),
}


@pytest.mark.parametrize("name", REFUSALS)
async def test_a_refusal_ends_the_request_there(bench: Bench, name: str) -> None:
    action, change, code = REFUSALS[name]
    async with requests(bench) as rig:
        source = await draft(rig, config=A)

        writes = rig.performer._steps.actions["approve"].__self__._writes  # type: ignore[attr-defined]

        async def made() -> None:
            await (storing(writes) if change is None else change(bench, rig, source))

        before(rig, action, made)
        number = await confirmed(rig, source)
        state, failed_code, steps = await rig.outcome(number)
    assert state == "failed"
    index = STEPS.index(action)
    assert steps[:index] == [DONE] * index
    assert steps[index + 1 :] == [NOT_STARTED] * (len(STEPS) - index - 1)
    assert steps[index][0] == "failed"
    if name != "the credential is gone before test":
        assert (failed_code, steps[index][1]) == (code, code)
    assert (await state_of(bench, source))[0] is False


async def test_a_test_that_fails_leaves_the_source_off(bench: Bench) -> None:
    async def fails(_: Source) -> None:
        raise ConnectorError("synthetic")

    bench.connector.hook = fails
    async with requests(bench) as rig:
        source = await draft(rig, config=A)
        number = await confirmed(rig, source)
        found = await rig.outcome(number)
        assert (await rig.get(number))["result"]["steps"][2]["report"]["passed"] is False
    assert found == ("failed", "test_failed", [DONE, DONE, failed("test_failed"), NOT_STARTED])
    assert await state_of(bench, source) == (False, True)


async def test_no_directory_in_the_process_that_carries_out(bench: Bench) -> None:
    async with requests(bench, performs=False) as rig:
        source = await draft(rig, config=A)
        number = await confirmed(rig, source)
    async with requests(bench.rebuilt(source_secrets_dir=bench.entered / "absent")) as rig:
        found = await rig.outcome(number)
    code = "credential_entry_off"
    assert found == ("failed", code, [failed(code), *[NOT_STARTED] * 3])
    assert await state_of(bench, source) == (False, False)


@pytest.mark.parametrize("action", ["credentials", "approve", "enable"])
async def test_a_database_that_gives_no_answer_is_unknown(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    async with requests(bench) as rig:
        source = await draft(rig, config=A)

        async def lost(*_: object) -> Any:
            raise OSError("synthetic")

        async def break_it() -> None:
            monkeypatch.setattr(request_steps_setup, "extend", lost)

        before(rig, action, break_it)
        number = await confirmed(rig, source)
        state, code, steps = await rig.outcome(number)
    assert (state, code) == ("failed", "unavailable")
    assert steps[STEPS.index(action)] == ("unknown", "unavailable")
    assert (await state_of(bench, source))[0] is False


# --- criterion 9: who may still act ---------------------------------------------------------------


@pytest.mark.parametrize("action", STEPS)
async def test_the_one_who_confirmed_is_switched_off_before_a_step(
    bench: Bench, action: str
) -> None:
    async with requests(bench) as rig:
        source = await draft(rig, config=A)

        async def off() -> None:
            await operator(bench.conn, OPERATOR, enabled=False)

        before(rig, action, off)
        number = await confirmed(rig, source)
        await until_ended(rig, number)
        row = await rig.stored(number)
    assert (row["state"], row["failed_code"]) == ("failed", "not_allowed")
    steps = [(each["outcome"], each["code"]) for each in row["result"]["steps"]]
    index = STEPS.index(action)
    assert steps[:index] == [DONE] * index
    assert steps[index] in (NOT_STARTED, failed("not_allowed"))
    assert steps[index + 1 :] == [NOT_STARTED] * (len(STEPS) - index - 1)
    assert (await state_of(bench, source))[0] is False


# --- criterion 8: a process or a lease that ends --------------------------------------------------


async def test_a_console_that_ends_between_two_steps(bench: Bench) -> None:
    mount(bench)
    async with requests(bench) as rig:
        source = await draft(rig, config=MOUNTED)
        at = before(rig, "test", hold)
        number = await confirmed(rig, source, APPROVE_MOUNTED, TEST, ENABLE)
        await until(lambda: "test" in at)
    async with requests(bench) as rig:
        state, code, steps = await rig.outcome(number)
        assert (state, code) == ("failed", "stopped")
        assert (steps[0], steps[2]) == (DONE, NOT_STARTED)
        again = await confirmed(rig, await bench.detail(source), APPROVE_MOUNTED, TEST, ENABLE)
        assert await rig.outcome(again) == ("done", None, [DONE] * 3)
    assert await state_of(bench, source) == (True, True)


async def test_a_console_that_is_gone_leaves_a_lost_request(bench: Bench) -> None:
    mount(bench)
    async with requests(bench) as rig:
        source = await draft(rig, config=MOUNTED)
        backs: list[Callable[[], Awaitable[None]]] = []

        async def gone() -> None:
            backs.append(await away(bench))

        before(rig, "test", gone)
        number = await confirmed(rig, source, APPROVE_MOUNTED, TEST, ENABLE)
        await until(lambda: bool(backs))
        await rig.time.asleep(5)
        rig.time.go_on(296)
        await rig.idle()
    await backs[0]()
    await update(bench.conn, number, "lease_until = now() - interval '1 second'")
    async with requests(bench) as rig:
        await rig.idle()
        assert (await rig.get(number))["state"] == "lost"
        assert await state_of(bench, source) == (False, True)
        again = await confirmed(rig, await bench.detail(source), APPROVE_MOUNTED, TEST, ENABLE)
        assert await rig.outcome(again) == ("done", None, [DONE] * 3)


@pytest.mark.parametrize("action", ["test", "enable"])
async def test_a_lease_that_ended_between_two_steps(bench: Bench, action: str) -> None:
    mount(bench)
    async with requests(bench) as rig:
        source = await draft(rig, config=MOUNTED)
        numbers: list[int] = []

        async def expired() -> None:
            await rig.update(numbers[0], "lease_until = now() - interval '1 second'")

        before(rig, action, expired)
        numbers.append(await confirmed(rig, source, APPROVE_MOUNTED, TEST, ENABLE))
        state, code, steps = await rig.outcome(numbers[0])
    assert (state, code) == ("failed", "stopped")
    assert steps[0] == DONE
    assert steps[-1][0] != "done"
    assert (await state_of(bench, source))[0] is False


@pytest.mark.parametrize("action", ["approve", "enable"])
async def test_a_step_that_was_committed_is_never_not_started(bench: Bench, action: str) -> None:
    mount(bench)
    async with requests(bench) as rig:
        source = await draft(rig, config=MOUNTED)
        actions: Any = rig.performer._steps.actions
        real, committed = actions[action], []

        async def then_hang(*args: Any) -> Any:
            await real(*args)
            committed.append(True)
            await hold()

        actions[action] = then_hang
        number = await confirmed(rig, source, APPROVE_MOUNTED, ENABLE)
        await until(lambda: bool(committed))
    async with requests(bench, performs=False) as rig:
        state, code, steps = await rig.outcome(number)
    assert (state, code) == ("failed", "stopped")
    index = 0 if action == "approve" else 1
    assert steps[index] == ("unknown", "stopped")
    assert (await state_of(bench, source)) == (action == "enable", True)


async def test_a_step_without_credentials_reads_no_names_of_the_answer(bench: Bench) -> None:
    """The names of an approval are those of the settings."""
    mount(bench)
    async with requests(bench) as rig:
        source = await draft(rig, config=MOUNTED)
        number = await confirmed(rig, source, APPROVE_MOUNTED)
        assert await rig.outcome(number) == ("done", None, [DONE])
    ((names,),) = await bench.rows("SELECT secret_names FROM source_secret_bindings")
    assert names == ["mounted"]
