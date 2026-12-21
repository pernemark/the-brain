"""M05-3 criterion 5: ``discover`` and ``changes`` (decisions 6 and 7). Synthetic fixtures."""

from __future__ import annotations

from typing import Any

import pytest

from brain.connectors.github import CHANGES_PER_BATCH, GitHubConnector, Listing
from brain.core.connector_api import (
    Checkpoint,
    ItemRef,
    ItemTooLarge,
    Registry,
    ResponseTooLarge,
)
from brain.testing import connector_contract_values as kit
from brain.testing.fake_fetch import Exchange
from tests.connectors.github.sync_support import (
    ORG,
    TWO_ORGS,
    StubClient,
    config,
    entries,
    fixture,
    ok,
    org_exchanges,
    org_object,
    record,
    repo_url,
    run,
    stub_connector,
    stub_source,
)

pytestmark = pytest.mark.anyio


def three() -> list[dict[str, Any]]:
    return [record(1003), record(1001, visibility="public"), record(1002, visibility="internal")]


async def test_discover_items_and_collections() -> None:
    built = run(fixture("two_organisations.json"), settings=config(orgs=TWO_ORGS))
    found = await built.connector.discover(built.source)
    collections = {collection.external_id: collection.name for collection in found.collections}
    assert len(collections) == len(found.collections) == 4
    item_ids = [item.ref.external_id for item in found.items]
    assert len(set(item_ids)) == len(item_ids) == 4
    for item in found.items:
        assert item.collection_id == item.ref.external_id
        assert collections[item.ref.external_id] == item.ref.path
        assert item.status == "available"
        assert item.reason is None
        assert item.ref.source_revision is not None
        assert item.ref.source_revision.startswith("state:")


async def test_changes_one_pass() -> None:
    built = run(org_exchanges(three()))
    batch = await built.connector.changes(built.source, None)
    assert [change.external_id for change in batch.changes] == [
        "repo/1001",
        "repo/1002",
        "repo/1003",
    ]
    for change in batch.changes:
        assert change.kind == "added"
        assert change.collection_id == change.external_id
        assert change.change_key == f"{change.external_id}:{change.source_revision}"
        assert change.title == change.path
    assert batch.complete is True
    assert batch.next_checkpoint == Checkpoint("v1:start")


async def test_changes_batches() -> None:
    """1201 repositories (13 pages in a replay; a stub client here): 500, 500 and 201."""
    stub = StubClient(
        {("orgs", ORG): org_object()},
        {("orgs", ORG, "repos"): Listing(tuple(reversed(entries(5001, 1201))), True)},
    )
    connector = stub_connector(stub)
    source = stub_source()
    first = await connector.changes(source, None)
    assert len(first.changes) == CHANGES_PER_BATCH == 500
    assert first.complete is False
    assert first.next_checkpoint == Checkpoint("v1:after:5500")
    assert first.changes[0].external_id == "repo/5001"
    second = await connector.changes(source, first.next_checkpoint)
    assert len(second.changes) == 500
    assert second.complete is False
    assert second.next_checkpoint == Checkpoint("v1:after:6000")
    assert second.changes[0].external_id == "repo/5501"
    third = await connector.changes(source, second.next_checkpoint)
    assert len(third.changes) == 201
    assert third.complete is True
    assert third.next_checkpoint == Checkpoint("v1:start")
    assert third.changes[-1].external_id == "repo/6201"
    every = [c.external_id for batch in (first, second, third) for c in batch.changes]
    assert len(set(every)) == 1201


async def test_exactly_one_batch_is_complete() -> None:
    stub = StubClient(
        {("orgs", ORG): org_object()},
        {("orgs", ORG, "repos"): Listing(entries(1, CHANGES_PER_BATCH), True)},
    )
    batch = await stub_connector(stub).changes(stub_source(), None)
    assert len(batch.changes) == CHANGES_PER_BATCH
    assert batch.complete is True
    assert batch.next_checkpoint == Checkpoint("v1:start")


async def test_replay_same_keys() -> None:
    checkpoint = Checkpoint("v1:after:1001")
    first = run(org_exchanges(three()))
    second = run(org_exchanges(three()))
    one = await first.connector.changes(first.source, checkpoint)
    two = await second.connector.changes(second.source, checkpoint)
    assert one == two
    assert [change.external_id for change in one.changes] == ["repo/1002", "repo/1003"]


@pytest.mark.parametrize(
    "value",
    ["v2:start", "v1:after:07", "v1:after:", "v1:after:x", "v1:after:1001 ", "v" * 4096],
    ids=["v2", "leading-zero", "empty", "word", "space", "4096"],
)
async def test_malformed_checkpoint_starts_pass(value: str) -> None:
    built = run(org_exchanges(three()))
    batch = await built.connector.changes(built.source, Checkpoint(value))
    assert [change.external_id for change in batch.changes] == [
        "repo/1001",
        "repo/1002",
        "repo/1003",
    ]
    assert batch.complete is True


async def _single(value: dict[str, Any]) -> str:
    built = run(org_exchanges([value]))
    (change,) = (await built.connector.changes(built.source, None)).changes
    return change.change_key


async def test_visibility_change_new_key() -> None:
    before = await _single(record(1001, visibility="internal"))
    after = await _single(record(1001, visibility="private"))
    public = await _single(record(1001, visibility="public"))
    assert len({before, after, public}) == 3


async def test_unchanged_repository_same_key() -> None:
    assert await _single(record(1001)) == await _single(record(1001))
    unlisted = record(1001) | {"stargazers_count": 5}
    assert await _single(unlisted) == await _single(record(1001))


async def test_never_reports_deleted() -> None:
    built = run([*org_exchanges(three()), *org_exchanges(three()[:2]), *org_exchanges(three()[:2])])
    first = await built.connector.changes(built.source, None)
    assert len(first.changes) == 3
    second = await built.connector.changes(built.source, None)
    assert [change.external_id for change in second.changes] == ["repo/1001", "repo/1003"]
    assert all(change.kind == "added" for change in second.changes)
    found = await built.connector.discover(built.source)
    assert [item.ref.external_id for item in found.items] == ["repo/1003", "repo/1001"]


def _checked(built: Any) -> Any:
    registry = Registry()
    registry.register("github", lambda: built.connector)
    return registry.get("github")()


async def test_values_pass_kit_rules() -> None:
    weird = record(1004, "synthetic\x00name")
    value = record(1001) | {"description": "nul \x00 and \ud800 surrogate"}
    exchanges: list[Exchange] = [
        *org_exchanges([value, weird]),
        *org_exchanges([value, weird]),
        ok(repo_url(1001), value),
    ]
    built = run(exchanges)
    connector: GitHubConnector = built.connector
    found = await connector.discover(built.source)
    kit.discovery(found)
    kit.discovery_text(found)
    batch = await connector.changes(built.source, None)
    changes, checkpoint, _ = kit.change_batch(batch)
    kit.batch_text(changes, checkpoint)
    item = await connector.fetch(built.source, ItemRef("repo/1001"))
    kit.fetched(item)
    kit.fetched_text(item)
    checked_run = run([*org_exchanges([value, weird]), ok(repo_url(1001), value)])
    checked = _checked(checked_run)
    assert len((await checked.discover(checked_run.source)).items) == 2
    assert (await checked.fetch(checked_run.source, ItemRef("repo/1001"))).content == item.content


async def test_discover_too_large_is_not_item_too_large() -> None:
    """``ResponseTooLarge`` becomes ``ItemTooLarge`` in ``fetch`` only, never in ``discover`` or
    ``changes`` (mutation: raise ``ItemTooLarge`` from ``discover``)."""
    big = [record(n) for n in range(1001, 1011)]
    built = run(org_exchanges(big), max_item_bytes=800)
    with pytest.raises(ResponseTooLarge) as raised:
        await built.connector.discover(built.source)
    assert not isinstance(raised.value, ItemTooLarge)
    built = run(org_exchanges(big), max_item_bytes=800)
    with pytest.raises(ResponseTooLarge) as raised:
        await built.connector.changes(built.source, None)
    assert not isinstance(raised.value, ItemTooLarge)
    checked_run = run(org_exchanges(big), max_item_bytes=800)
    with pytest.raises(ResponseTooLarge):
        await _checked(checked_run).discover(checked_run.source)
