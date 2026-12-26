"""The connection test of the console (M13-6 criterion 13). The dry run itself is M12-8's; here is
what the request adds: the contract, the bounds, one at a time. Synthetic data only."""

from __future__ import annotations

import asyncio
import time
from contextlib import suppress
from typing import Any

import pytest

from brain.core import secret_ahead
from brain.core.connector_api import ConnectorError, FetchRefused, Source
from brain.operations import console_dry_run, console_reads, dry_run
from tests.core.secret_hang_support import Held, loop_gaps
from tests.operations.console_support import BlockedListing
from tests.operations.console_write_support import VALUE, Bench, seen, until
from tests.operations.support import UNAVAILABLE_BODY, fetch

pytestmark = pytest.mark.anyio
CONFIG = {"credential_ref": "console:token"}


def fill(bench: Bench) -> None:
    for name in ("one", "two"):
        bench.backend.add(name, f"docs/{name}.txt", b"12345", principals=["public"])


async def run_test(bench: Bench, source: dict[str, Any]) -> dict[str, Any]:
    """The report of a test that changed no row and held no connection during a call."""
    before = await bench.everything()
    busy: list[int] = []

    async def hook(_: Source) -> None:
        busy.append(bench.console.connections.active)

    kept = bench.connector.page_hook
    bench.connector.page_hook = kept or hook
    report: dict[str, Any] = (await bench.post(source, "test"))["report"]
    bench.connector.page_hook = kept
    assert set(busy) <= {0}
    assert await bench.everything() == before
    direct = await dry_run.dry_run(bench.console.connections, bench.settings, "wiki")
    assert report == direct.as_dict()
    return report


@pytest.mark.parametrize("on", [False, True])
async def test_the_report_of_a_pass_is_that_of_the_dry_run(bench: Bench, on: bool) -> None:
    fill(bench)
    source = await bench.ready("wiki", CONFIG, on=on)
    report = await run_test(bench, source)
    assert (report["passed"], report["sampled"], report["fetched_bytes"]) == (True, 2, 10)
    assert bench.connector.read == [VALUE, VALUE]


@pytest.mark.parametrize(
    ("place", "error", "call", "code"),
    [
        ("hook", FetchRefused("host"), "discover", "fetch-refused"),
        ("page_hook", ConnectorError("canary"), "page", "connector-error"),
    ],
)
async def test_a_failed_call_is_a_report(
    bench: Bench, place: str, error: Exception, call: str, code: str
) -> None:
    source = await bench.add("wiki", {})

    async def fails(_: Source) -> None:
        raise error

    setattr(bench.connector, place, fails)
    report = await run_test(bench, source)
    assert (report["passed"], report["failed_call"], report["failed_code"]) == (False, call, code)


async def test_a_pass_says_how_many_entries_were_refused(bench: Bench) -> None:
    bench.backend.collection("c1", "a\x00b")
    bench.backend.add("i", "docs/i.txt", b"x", principals=["public"], collection="c1")
    report = await run_test(bench, await bench.add("wiki", {}))
    assert (report["passed"], report["items"]) == (True, {})
    assert report["refused"] == {"collection_id": 1, "name": 1}


async def test_without_an_approval_or_a_directory_the_secret_is_unavailable(bench: Bench) -> None:
    source = await bench.store(await bench.add("wiki", CONFIG))
    for each in (bench, bench.rebuilt(source_secrets_dir=None)):
        report = (await each.post(source, "test"))["report"]
        assert (report["failed_call"], report["failed_code"]) == ("discover", "secret-unavailable")
        source = await bench.approve(source)


async def test_a_time_out_in_the_sample_is_a_report(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(bench)
    source = await bench.add("wiki", {})
    real = dry_run.dry_run

    async def shorter(*args: Any, **kwargs: Any) -> Any:
        return await real(*args, **kwargs, timeout_seconds=0.3)

    async def slow(*_: Any) -> Any:
        await asyncio.sleep(30)

    monkeypatch.setattr(console_dry_run, "dry_run", shorter)
    monkeypatch.setattr(bench.connector, "permissions", slow)
    report = (await bench.post(source, "test"))["report"]
    assert (report["failed_call"], report["failed_code"]) == ("sample", "timeout")
    assert report["collections"] == 0
    assert report["changes"] == {"added": 2}


async def test_an_unregistered_type_is_refused(bench: Bench) -> None:
    source = await bench.add("wiki", {})
    await bench.rows("UPDATE sources SET connector_type = 'gone'")
    source = await bench.detail(source)
    found = await bench.refused("POST", f"/{source['id']}/test", seen(source))
    assert found == (422, "invalid", "connector_type")


async def test_one_test_at_a_time(bench: Bench) -> None:
    source = await bench.add("wiki", {})
    entered, go = asyncio.Event(), asyncio.Event()

    async def waits(_: Source) -> None:
        entered.set()
        await go.wait()

    bench.connector.hook = waits
    first = asyncio.create_task(bench.post(source, "test"))
    await entered.wait()
    assert bench.console.connections.active == 0
    response = await bench.send("POST", f"/{source['id']}/test", seen(source))
    assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
    assert (await bench.detail(source))["id"] == source["id"]  # other requests go on
    go.set()
    assert (await first)["report"]["passed"] is True
    assert (await bench.post(source, "test"))["report"]["passed"] is True


@pytest.mark.parametrize("ending", ["time-out", "client gone"])
async def test_a_connector_that_swallows_the_cancellation_keeps_the_place(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    source = await bench.add("wiki", {})
    entered, go = asyncio.Event(), asyncio.Event()

    async def stubborn(_: Source) -> None:
        entered.set()
        while not go.is_set():
            with suppress(asyncio.CancelledError):
                await go.wait()

    bench.connector.hook = stubborn
    path = f"/{source['id']}/test"
    if ending == "time-out":
        monkeypatch.setattr(console_dry_run, "wait_seconds", 0.5)
        started = time.monotonic()
        response = await bench.send("POST", path, seen(source))
        assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
        assert time.monotonic() - started < 10
    else:
        asking = asyncio.create_task(bench.send("POST", path, seen(source)))
        await entered.wait()
        asking.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asking
    assert entered.is_set()
    assert (
        await bench.send("POST", path, seen(source))
    ).status_code == 503  # the place is still taken
    go.set()
    bench.connector.hook = None
    monkeypatch.setattr(console_dry_run, "wait_seconds", 30.0)
    async with asyncio.timeout(10):
        while (await bench.send("POST", path, seen(source))).status_code != 200:
            await asyncio.sleep(0.01)


async def test_an_unexpected_error_of_a_connector_is_the_fixed_503(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await bench.add("wiki", {})

    async def broken(*_: Any, **__: Any) -> Any:
        raise RuntimeError("canary")

    monkeypatch.setattr(console_dry_run, "dry_run", broken)
    response = await bench.send("POST", f"/{source['id']}/test", seen(source))
    assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)


@pytest.mark.parametrize("fault", ["hangs", "missing"])
async def test_a_directory_that_cannot_be_read_stops_the_test_before_the_connector(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    source, plain = await bench.ready("wiki", CONFIG), await bench.add("plain", {})
    used, blocked = bench, None
    monkeypatch.setattr(console_reads, "directory_timeout_seconds", 1.0)
    if fault == "missing":
        used = bench.rebuilt(source_secrets_dir=bench.entered / "absent")
    else:
        blocked = BlockedListing(monkeypatch)
    try:
        asking = asyncio.create_task(used.send("POST", f"/{source['id']}/test", seen(source)))
        if blocked is not None:
            await until(blocked.entered.is_set)
            assert (await fetch(used.console.app, "/healthz", [])).status_code == 200
            assert used.console.connections.active == 0
        response = await asking
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "credential_entry_off"
        assert bench.connector.sources == []
        assert (await used.post(plain, "test"))["report"]["passed"] is True
    finally:
        if blocked is not None:
            blocked.release()


PLACES = {
    "console:token": "read_source_secret_file",
    "operator_file": "read_secret_file",
}


@pytest.mark.parametrize("name", PLACES)
async def test_a_credential_that_hangs_leaves_the_console_at_work(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """M12-66 criterion 2: the directory can be listed and the file does not answer. The real 5
    seconds."""
    (bench.settings.secrets_dir / "operator_file").write_text(VALUE)
    source = await bench.store(await bench.add("wiki", CONFIG))
    source = await bench.approve(await bench.edited(source, {"credential_ref": name}))
    held = Held().reads(monkeypatch, PLACES[name])
    started = time.monotonic()
    try:
        async with loop_gaps() as gaps:
            asking = asyncio.create_task(bench.post(source, "test"))
            await held.arrived()
            assert (await fetch(bench.console.app, "/healthz", [])).status_code == 200
            assert (await bench.detail(source))["id"] == source["id"]
            assert bench.console.connections.active == 0
            assert not asking.done()
            report = (await asking)["report"]
        assert time.monotonic() - started < 10.0  # the other requests too
        assert max(gaps) < 0.25
        assert (report["failed_call"], report["failed_code"]) == ("discover", "secret-unavailable")
    finally:
        held.release()
    assert (await bench.post(source, "test"))["report"]["passed"] is True


async def test_ten_tests_during_a_hang_start_one_thread(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(secret_ahead, "read_seconds", 0.05)
    source = await bench.ready("wiki", CONFIG)
    held = Held().reads(monkeypatch, "read_source_secret_file")
    try:
        for _ in range(10):
            report = (await bench.post(source, "test"))["report"]
            assert report["failed_code"] == "secret-unavailable"
        assert len(held.threads) == 1
        assert held.threads[0].is_alive()
    finally:
        held.release()


async def test_a_test_of_a_removed_source_reads_no_directory(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M13-7 decision 14: it is refused before the credential directory and the connector."""
    source = await bench.ready("wiki", CONFIG)
    await bench.ok("DELETE", f"/{source['id']}")
    blocked = BlockedListing(monkeypatch)
    try:
        path = f"/{source['id']}/test"
        assert await bench.refused("POST", path, seen(source)) == (409, "removed", None)
        assert blocked.threads == []
        assert bench.connector.sources == []
    finally:
        blocked.release()
