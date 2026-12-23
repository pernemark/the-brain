"""M05-3 criterion 5: ``discover`` and ``changes`` (decisions 6 and 7). Synthetic fixtures.

M05-4 changes (``docs/work/M05-4.md``, "Lane and shared files"): repositories whose Git part a
test does not exercise are listed ``disabled`` (no sync, an empty Git list); the end checkpoint is
``v3:start`` and a resume is ``v3:repo:<id>``; ``test_discover_items_and_collections`` and
``test_changes_one_pass`` run with ``local_mirrors`` and assert the repository items and changes
as before, among the file and commit items.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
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
from tests.connectors.github.git_support import (
    checks,
    drain,
    git,  # noqa: F401
    git_run,
    git_url,
    listing,
    name_of,
    repository,
)
from tests.connectors.github.sync_support import (
    FIXTURES,
    ORG,
    ORG2,
    TWO_ORGS,
    StubClient,
    config,
    entries,
    fixture,
    no_threads,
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
REPOSITORY_ID = re.compile(r"repo/[0-9]+")


def three() -> list[dict[str, Any]]:
    """Three repositories listed ``disabled``: repository changes only (M05-4)."""
    return [
        record(1003, disabled=True),
        record(1001, visibility="public", disabled=True),
        record(1002, visibility="internal", disabled=True),
    ]


def repository_items(found: Any) -> list[Any]:
    return [item for item in found.items if REPOSITORY_ID.fullmatch(item.ref.external_id)]


@pytest.mark.usefixtures("git")
async def test_discover_items_and_collections(tmp_path: Path) -> None:
    data = json.loads((FIXTURES / "two_organisations.json").read_text(encoding="utf-8"))
    records = [
        value
        for exchange in data["exchanges"]
        if "/repos?" in exchange["url"]
        for value in json.loads(exchange["body"])
    ]
    remotes: dict[str, Path] = {}
    for value in records:
        path = tmp_path / f"{value['id']}.git"
        await repository(path, [{b"README.md": f"# {value['id']}\n".encode()}])
        owner = ORG2 if value["owner"]["login"] == ORG2 else ORG
        remotes[git_url(name_of(value["id"]), owner=owner)] = path
    built = git_run(
        tmp_path,
        [*fixture("two_organisations.json"), *checks(*records), *no_threads(*records)],
        remotes,
        settings=config(orgs=TWO_ORGS),
    )
    found = await built.connector.discover(built.source)
    collections = {collection.external_id: collection.name for collection in found.collections}
    assert len(collections) == len(found.collections) == 4
    item_ids = [item.ref.external_id for item in found.items]
    assert len(set(item_ids)) == len(item_ids)
    for item in found.items:
        assert item.collection_id in collections
    repositories = repository_items(found)
    assert len(repositories) == 4
    for item in repositories:
        assert item.collection_id == item.ref.external_id
        assert collections[item.ref.external_id] == item.ref.path
        assert item.status == "available"
        assert item.reason is None
        assert item.ref.source_revision is not None
        assert item.ref.source_revision.startswith("state:")


@pytest.mark.usefixtures("git")
async def test_changes_one_pass(tmp_path: Path) -> None:
    records = [record(1003), record(1001, visibility="public"), record(1002, visibility="internal")]
    remotes: dict[str, Path] = {}
    for value in records:
        path = tmp_path / f"{value['id']}.git"
        await repository(path, [{b"README.md": b"# synthetic\n"}])
        remotes[git_url(name_of(value["id"]))] = path
    built = git_run(tmp_path, listing(*records, times=4), remotes)
    batches = await drain(built.connector, built.source)
    # M05-11: a batch ends after each sync, so one batch per repository and one to list the last
    assert [batch.complete for batch in batches] == [False, False, False, True]
    batch = batches[-1]
    changes = [change for page in batches for change in page.changes]
    repositories = [c for c in changes if REPOSITORY_ID.fullmatch(c.external_id)]
    assert [change.external_id for change in repositories] == [
        "repo/1001",
        "repo/1002",
        "repo/1003",
    ]
    order = [change.external_id.split("/")[1] for change in changes]
    assert order == sorted(order)  # each repository's Git part follows its repository change
    assert len(changes) == 9  # per repository: its change, one file, one commit
    for change in repositories:
        assert change.kind == "added"
        assert change.collection_id == change.external_id
        assert change.change_key == f"{change.external_id}:{change.source_revision}"
        assert change.title == change.path
    assert batch.complete is True
    assert batch.next_checkpoint == Checkpoint("v3:start")


async def test_changes_batches() -> None:
    """1201 repositories (13 pages in a replay; a stub client here): 500, 500 and 201. They are
    listed ``disabled``: no sync, so no Git mirror is built for them (M05-4). The second and the
    third batch read each record to confirm its entry (M05-20)."""
    listed = tuple(value | {"disabled": True} for value in reversed(entries(5001, 1201)))
    records = {("repositories", value["id"]): value for value in listed}
    stub = StubClient(
        {("orgs", ORG): org_object(), **records}, {("orgs", ORG, "repos"): Listing(listed, True)}
    )
    connector = stub_connector(stub)
    source = stub_source()
    first = await connector.changes(source, None)
    assert len(first.changes) == CHANGES_PER_BATCH == 500
    assert first.complete is False
    assert first.next_checkpoint == Checkpoint("v3:repo:5500")
    assert first.changes[0].external_id == "repo/5001"
    second = await connector.changes(source, first.next_checkpoint)
    assert len(second.changes) == 500
    assert second.complete is False
    assert second.next_checkpoint == Checkpoint("v3:repo:6000")
    assert second.changes[0].external_id == "repo/5501"
    third = await connector.changes(source, second.next_checkpoint)
    assert len(third.changes) == 201
    assert third.complete is True
    assert third.next_checkpoint == Checkpoint("v3:start")
    assert third.changes[-1].external_id == "repo/6201"
    assert stub.paths.count(("orgs", ORG, "repos")) == 1
    every = [c.external_id for batch in (first, second, third) for c in batch.changes]
    assert len(set(every)) == 1201


async def test_exactly_one_batch_is_complete() -> None:
    """Listed ``disabled`` (M05-4): 500 syncs would pass ``SYNCS_PER_BATCH``."""
    listed = tuple(value | {"disabled": True} for value in entries(1, CHANGES_PER_BATCH))
    stub = StubClient(
        {("orgs", ORG): org_object()}, {("orgs", ORG, "repos"): Listing(listed, True)}
    )
    batch = await stub_connector(stub).changes(stub_source(), None)
    assert len(batch.changes) == CHANGES_PER_BATCH
    assert batch.complete is True
    assert batch.next_checkpoint == Checkpoint("v3:start")


async def test_replay_same_keys() -> None:
    """``v1:after:1001`` reads as ``v3:repo:1001`` (M05-4): 1001's Git part (empty: disabled),
    then 1002 and 1003."""
    checkpoint = Checkpoint("v1:after:1001")
    first = run(org_exchanges(three()))
    second = run(org_exchanges(three()))
    one = await first.connector.changes(first.source, checkpoint)
    two = await second.connector.changes(second.source, checkpoint)
    assert one == two
    assert [change.external_id for change in one.changes] == ["repo/1002", "repo/1003"]


@pytest.mark.parametrize(
    "value",
    ["v4:start", "v1:after:07", "v1:after:", "v1:after:x", "v1:after:1001 ", "v" * 4096],
    ids=["v4", "leading-zero", "empty", "word", "space", "4096"],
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
    built = run(org_exchanges([value | {"disabled": True}]))  # no Git part (M05-4)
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
    assert [item.ref.external_id for item in repository_items(found)] == ["repo/1003", "repo/1001"]


def _checked(built: Any) -> Any:
    registry = Registry()
    registry.register("github", lambda: built.connector)
    return registry.get("github")()


async def test_values_pass_kit_rules() -> None:
    weird = record(1004, "synthetic\x00name")
    value = record(1001, disabled=True) | {"description": "nul \x00 and \ud800 surrogate"}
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
    assert len(repository_items(await checked.discover(checked_run.source))) == 2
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
