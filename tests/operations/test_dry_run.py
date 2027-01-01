"""The dry run (M12-8 criteria 6 and 7): through the engine's own source, counts only, nothing
stored. Real PostgreSQL and secret files; the source system is the fake connector. Every run goes
through :func:`dry`, which asserts that no row of any table changed. Synthetic data only."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.config import Settings
from brain.core import engine_source, jobs, secret_ahead, secret_refs
from brain.core.catalog import checkpoints, runs, secret_bindings, sources
from brain.core.connector_api import (
    ConnectorError,
    ContractViolation,
    Discovery,
    FetchRefused,
    ItemDenied,
    ItemGone,
    ItemTooLarge,
    LocalRootRefused,
    PermissionSettingsRefused,
    PermissionUnknown,
    SecretUnavailable,
    SettingsRefused,
    Source,
)
from brain.core.fetch_client import Fetcher
from brain.core.s3_content_store import S3ContentStore
from brain.operations import dry_run, onboard_commands
from brain.operations.dry_run_calc import Report, call_code, item_code
from brain.operations.onboard_source import Refused
from brain.search.opensearch_client import OpenSearchClient
from brain.testing.fake_fetch import replay_fetcher
from tests.console.contract_check import problems
from tests.core.secret_hang_support import Held
from tests.operations.onboard_support import Desk, Outcome

pytestmark = pytest.mark.anyio
ONE = {"credential_ref": "wiki_token"}
VALUE = "synthetic-value"
EMPTY = Report().as_dict()


@pytest.fixture(autouse=True)
def nothing_is_written(monkeypatch: pytest.MonkeyPatch) -> None:
    """No store, index, queue, checkpoint or run is reached, whatever a row count says."""

    def refuse(*_: Any, **__: Any) -> None:
        raise AssertionError("a dry run reached a write")

    monkeypatch.setattr(S3ContentStore, "__init__", refuse)
    monkeypatch.setattr(OpenSearchClient, "__init__", refuse)
    monkeypatch.setattr(jobs, "enqueue", refuse)
    monkeypatch.setattr(runs, "start", refuse)
    for name in ("lock", "save"):
        monkeypatch.setattr(checkpoints, name, refuse)


@pytest.fixture
def secret_reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every name whose secret file is read."""
    names: list[str] = []
    real = secret_refs.read_secret_file

    def recorder(directory: Path, name: str) -> str:
        names.append(name)
        return real(directory, name)

    monkeypatch.setattr(secret_refs, "read_secret_file", recorder)
    return names


async def dry(desk: Desk, *argv: str) -> tuple[Outcome, dict[str, Any]]:
    before = await desk.everything()
    found = await desk.run("dry-run", "wiki", *argv, "--json")
    assert await desk.everything() == before
    assert found.code in (0, 4), (found.code, found.out, found.err)
    report = found.json
    assert report["passed"] is (found.code == 0)
    answer = {"now": "2026-12-23T00:00:00Z", "report": report}
    assert problems("POST api/sources/{id}/test", 200, answer) == []
    return found, report


def fill(desk: Desk) -> None:
    desk.backend.collection("c1", "Docs")
    desk.add_item("plain", b"12345")
    desk.add_item("open", b"123", public=True)
    desk.add_item("unknown")
    desk.backend.unknown.add("unknown")
    desk.add_item("denied")
    desk.backend.denied.add("denied")
    desk.add_item("large", b"x" * 101)
    desk.add_item("skipped")
    desk.backend.skipped["skipped"] = "media type not indexed"
    desk.setting("max_item_bytes", "100")


async def test_a_disabled_bound_source(desk: Desk, secret_reads: list[str]) -> None:
    fill(desk)
    desk.secret("wiki_token", VALUE)
    await desk.ready("wiki", ONE, enable=False)
    found, report = await dry(desk)
    assert desk.connector.read == [VALUE]
    assert secret_reads == ["wiki_token"]
    assert report == {
        "passed": False,
        "failed_call": None,
        "failed_code": None,
        "failed_setting": None,
        "collections": 1,
        "items": {"available": 5, "skipped": 1},
        "refused": {},
        "changes": {"added": 6},
        "complete": True,
        "next_checkpoint": True,
        "sampled": 5,
        "outcomes": {
            "denied": 1,
            "evidence": 1,
            "evidence-public": 1,
            "too-large": 1,
            "unknown": 1,
        },
        "fetched_bytes": 8,
    }
    assert found.code == 4
    assert desk.connector.checkpoints == [None]  # one page, from the beginning
    assert not (await desk.source()).enabled


async def test_an_enabled_source_that_passes(desk: Desk) -> None:
    desk.add_item("a", b"12")
    desk.add_item("b", b"3", public=True)
    desk.secret("wiki_token", VALUE)
    await desk.ready("wiki", ONE)
    found, report = await dry(desk)
    assert found.code == 0
    assert (report["outcomes"], report["fetched_bytes"]) == (
        {"evidence": 1, "evidence-public": 1},
        3,
    )
    assert (await desk.source()).enabled


async def test_an_empty_source_passes(desk: Desk) -> None:
    await desk.ready("wiki")
    _, report = await dry(desk)
    assert (report["passed"], report["sampled"], report["fetched_bytes"]) == (True, 0, 0)


async def test_the_sample_is_the_first_added_or_changed_items(desk: Desk) -> None:
    for number in range(8):
        desk.add_item(f"i{number}")
    desk.backend.change("i0", b"changed")
    desk.backend.rename("i7", "docs/new.txt")
    desk.backend.delete("i1")
    await desk.ready("wiki")
    _, report = await dry(desk, "--sample", "3")
    assert report["changes"] == {"added": 8, "changed": 1, "deleted": 1, "renamed": 1}
    assert report["sampled"] == 3
    assert report["outcomes"] == {"evidence": 2, "gone": 1}
    _, report = await dry(desk, "--sample", "20")
    assert report["sampled"] == 8  # an item that was added, then changed, is read once


async def refusal_expected(desk: Desk, secret_reads: list[str]) -> None:
    found, report = await dry(desk)
    assert found.code == 4
    expected = {"passed": False, "failed_call": "discover", "failed_code": "secret-unavailable"}
    assert report == {**EMPTY, **expected}
    assert secret_reads == []


async def test_an_unbound_source_reads_no_secret(desk: Desk, secret_reads: list[str]) -> None:
    desk.secret("wiki_token", VALUE)
    await desk.ok("add", desk.file("wiki", ONE))
    await refusal_expected(desk, secret_reads)


async def test_an_outdated_binding_reads_no_secret(desk: Desk, secret_reads: list[str]) -> None:
    desk.secret("wiki_token", VALUE)
    await desk.ready("wiki", ONE)
    await desk.ok("update", "wiki", desk.file("wiki", {**ONE, "url": "https://b.test"}))
    await refusal_expected(desk, secret_reads)


@pytest.mark.parametrize("name", ["database_password", "embed_token"])
async def test_a_bound_platform_name_is_not_read(
    desk: Desk, secret_reads: list[str], name: str
) -> None:
    desk.setting("embeddings_credential_ref", "embed_token")
    desk.secret("embed_token", VALUE)
    await desk.insert_source("wiki", {"credential_ref": name})
    await desk.force_binding("wiki", name)
    await refusal_expected(desk, secret_reads)


async def test_a_refused_fetch(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The fetcher is the engine's, with the real policy and the source's own id."""
    built: list[UUID] = []

    def factory(settings: Settings, source_id: UUID) -> Fetcher:
        built.append(source_id)
        return replay_fetcher([], source_id=source_id, answers={"wiki.test": ("10.0.0.1",)})

    async def get(source: Source) -> None:
        await source.fetcher.get("https://wiki.test/")

    monkeypatch.setattr(engine_source, "fetcher_factory", factory)
    await desk.ready("wiki")
    desk.connector.hook = get
    _, report = await dry(desk)
    assert (report["failed_call"], report["failed_code"]) == ("discover", "fetch-refused")
    assert built == [(await desk.source()).id]


async def test_a_page_that_fails_keeps_the_counts_before_it(desk: Desk) -> None:
    async def fail(source: Source) -> None:
        raise ConnectorError("synthetic")

    desk.backend.collection("c1", "Docs")
    desk.add_item("a")
    desk.connector.page_hook = fail
    await desk.ready("wiki")
    _, report = await dry(desk)
    assert (report["failed_call"], report["failed_code"]) == ("page", "connector-error")
    assert (report["collections"], report["items"]) == (1, {"available": 1})
    assert (report["changes"], report["complete"], report["sampled"]) == ({}, None, None)


async def test_refused_entries_are_counted_by_field(desk: Desk) -> None:
    desk.backend.collection("c1", "a\x00b")
    desk.backend.add("i", "docs/i.txt", b"x", principals=["public"], collection="c1")
    await desk.ready("wiki")
    _, report = await dry(desk)
    assert report["refused"] == {"collection_id": 1, "name": 1}
    assert report["collections"] == 0
    assert report["items"] == {}


async def forever(*_: object) -> None:
    await asyncio.Event().wait()


async def stubborn(*_: object) -> None:
    """A connector that makes a plain error of its cancellation."""
    cancelled = False
    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        cancelled = True
    assert cancelled
    raise ConnectorError("synthetic")


@pytest.mark.parametrize("wait", [forever, stubborn])
@pytest.mark.parametrize("call", ["discover", "page"])
async def test_the_time_out(desk: Desk, wait: Any, call: str) -> None:
    await desk.ready("wiki")
    setattr(desk.connector, {"discover": "hook", "page": "page_hook"}[call], wait)
    started = time.monotonic()
    found, report = await dry(desk, "--timeout", "1")
    assert time.monotonic() - started < 3
    assert found.code == 4
    assert (report["failed_call"], report["failed_code"]) == (call, "timeout")


@pytest.mark.parametrize("wait", [forever, stubborn])
async def test_the_time_out_in_the_sample(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, wait: Any
) -> None:
    """The item that was cut off has no outcome, and no later item is read."""
    for name in ("a", "b", "c"):
        desk.add_item(name, b"12")
    await desk.ready("wiki")
    real = desk.connector.fetch
    asked: list[str] = []

    async def fetch(source: Source, ref: Any) -> Any:
        asked.append(ref.external_id)
        if ref.external_id == "b":
            await wait()
        return await real(source, ref)

    monkeypatch.setattr(desk.connector, "fetch", fetch)
    _, report = await dry(desk, "--timeout", "1")
    assert (report["failed_call"], report["failed_code"]) == ("sample", "timeout")
    assert (report["sampled"], report["outcomes"], report["fetched_bytes"]) == (
        1,
        {"evidence": 1},
        2,
    )
    assert asked == ["a", "b"]


async def test_the_known_items_are_the_engines_view(desk: Desk) -> None:
    """A connector that asks what the catalog holds of its source is answered, as in a job."""
    await desk.ready("wiki")
    source_id = (await desk.source()).id
    await desk.rows(
        "INSERT INTO assets (source_id, external_id, path) VALUES (%s, 'known', 'docs/k.txt')",
        source_id,
    )
    seen: list[list[str]] = []

    async def look(source: Source) -> None:
        seen.append([item.external_id for item in await source.known.live_after(None, 10)])

    desk.connector.hook = look
    _, report = await dry(desk)
    assert report["passed"] is True
    assert seen == [["known"]]


async def test_a_type_that_is_not_registered_is_refused(desk: Desk) -> None:
    await desk.rows(
        "INSERT INTO sources (name, connector_type, enabled) VALUES ('wiki', 'nobody', false)"
    )
    assert "type is not registered" in await desk.refused("dry-run", "wiki")
    assert await desk.refused("dry-run", "missing") == "unknown source"


async def test_row_and_binding_are_of_one_snapshot(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, secret_reads: list[str]
) -> None:
    """Criterion 6 (g): between the read of the row and of the binding, the configuration is
    changed and bound again. The run has the old pair, reads the file, sees the new pair and goes
    on with that (M12-66). Read apart, the new binding would be outdated for the old configuration:
    no name could be read, and nothing would be looked at again."""
    desk.secret("wiki_token", VALUE)
    await desk.ready("wiki", ONE)
    moved = {**ONE, "url": "https://elsewhere.test"}
    real = secret_bindings.get
    changed: list[bool] = []

    async def get(conn: Any, source_id: UUID) -> Any:
        if not changed:
            changed.append(True)
            async with await psycopg.AsyncConnection.connect(desk.url, autocommit=True) as other:
                row = await sources.upsert(
                    other, name="wiki", connector_type=desk.type, config=moved, enabled=True
                )
                await secret_bindings.bind(
                    other,
                    row.id,
                    ["wiki_token"],
                    expected_config_digest=await desk.digest(),
                    settings_named=None,
                )
        return await real(conn, source_id)

    monkeypatch.setattr(secret_bindings, "get", get)
    found = await desk.run("dry-run", "wiki", "--json")
    assert changed
    assert found.code == 0, found.out
    assert [dict(source.config) for source in desk.connector.sources] == [moved]
    assert secret_reads == ["wiki_token", "wiki_token"]


async def test_no_connection_is_held_while_the_connector_works(desk: Desk) -> None:
    await desk.ready("wiki")
    held = 0
    seen: list[int] = []

    @asynccontextmanager
    async def connect() -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        nonlocal held
        held += 1
        try:
            async with await psycopg.AsyncConnection.connect(desk.url, autocommit=True) as conn:
                yield conn
        finally:
            held -= 1

    async def look(_: Source) -> None:
        seen.append(held)

    desk.connector.hook = desk.connector.page_hook = look
    report = await dry_run.dry_run(connect, desk.settings, (await desk.source()).id)
    assert report.passed
    assert seen == [0, 0]
    refused: tuple[dict[str, Any], ...] = (
        {"sample": 0},
        {"sample": 21},
        {"timeout_seconds": 0},
        {"timeout_seconds": 901},
    )
    for bad in refused:
        with pytest.raises(ValueError, match="out of range"):
            await dry_run.dry_run(connect, desk.settings, "wiki", **bad)


@pytest.mark.parametrize(
    ("error", "call", "item"),
    [
        (SecretUnavailable("x"), "secret-unavailable", "secret-unavailable"),
        (FetchRefused("host"), "fetch-refused", "fetch-refused"),
        (ContractViolation("x"), "contract-violation", "contract-violation"),
        (ItemTooLarge("x"), "contract-violation", "too-large"),
        (PermissionUnknown("x"), "connector-error", "unknown"),
        (ItemDenied("x"), "connector-error", "denied"),
        (ItemGone("x"), "connector-error", "gone"),
        (LocalRootRefused(), "root-refused", "root-refused"),
        (SettingsRefused("x", "url"), "settings-refused", "settings-refused"),
        (PermissionSettingsRefused("x", "url"), "settings-refused", "settings-refused"),
        (ConnectorError("x"), "connector-error", "connector-error"),
    ],
)
async def test_codes(error: ConnectorError, call: str, item: str) -> None:
    assert (call_code(error), item_code(error)) == (call, item)


async def test_a_result_that_breaks_the_contract(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def discover(_: Source) -> Any:
        return Discovery

    monkeypatch.setattr(desk.connector, "discover", discover)
    await desk.ready("wiki")
    _, report = await dry(desk)
    assert (report["failed_call"], report["failed_code"]) == ("discover", "contract-violation")


# --- M12-66: a credential that hangs, and settings that change while it is read ------------------


async def test_a_command_during_a_hang_ends_in_time(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real command, the real 5 seconds."""
    desk.secret("wiki_token", VALUE)
    await desk.ready("wiki", ONE)
    held = Held().reads(monkeypatch, "read_secret_file")
    started = time.monotonic()
    try:
        _, report = await dry(desk)
        assert time.monotonic() - started < 10.0  # the start of the command and two dumps too
        assert (report["failed_call"], report["failed_code"]) == ("discover", "secret-unavailable")
    finally:
        held.release()
    assert (await dry(desk))[1]["passed"] is True


def context(desk: Desk) -> onboard_commands.Context:
    @asynccontextmanager
    async def connect() -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        async with await psycopg.AsyncConnection.connect(desk.url, autocommit=True) as conn:
            yield conn

    return onboard_commands.Context(desk.settings, connect, [desk.type])


async def test_ten_dry_runs_during_a_hang_start_one_thread(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(secret_ahead, "read_seconds", 0.05)
    desk.secret("wiki_token", VALUE)
    await desk.ready("wiki", ONE)
    held = Held().reads(monkeypatch, "read_secret_file")
    given = context(desk)
    try:
        for _ in range(10):
            found = await onboard_commands.dry_run(given, "wiki", 1, 10)
            assert found.passed is False
        assert len(held.threads) == 1
        assert held.threads[0].is_alive()
    finally:
        held.release()


@pytest.mark.parametrize("edits", [1, 2])
async def test_an_edit_while_the_credential_is_read(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, edits: int
) -> None:
    """The new address with the new credential after one edit; after two in a row a refusal, and no
    call of the connector."""
    desk.secret("wiki_token", VALUE)
    await desk.ready("wiki", {**ONE, "url": "https://a.invalid"})
    held = Held().reads(monkeypatch, "read_secret_file")
    task = asyncio.create_task(onboard_commands.dry_run(context(desk), "wiki", 1, 10))
    try:
        for number in range(edits):
            await held.arrived()
            held.reached.clear()
            url = f"https://b{number}.invalid"
            await desk.ok("update", "wiki", desk.file("wiki", {**ONE, "url": url}))
            digest = await desk.digest()
            await desk.ok("bind", "wiki", "--digest", digest, "--secret", "wiki_token")
            desk.secret("wiki_token", f"{VALUE}-{number}")
            held.release_one()
    finally:
        held.release()
    if edits == 2:
        with pytest.raises(Refused) as info:
            await task
        assert info.value.code == "changed"
        assert "wiki" not in str(info.value)
        assert desk.connector.sources == []
    else:
        assert (await task).passed is True
        assert [source.config["url"] for source in desk.connector.sources] == ["https://b0.invalid"]
        assert desk.connector.read == [f"{VALUE}-0"]
