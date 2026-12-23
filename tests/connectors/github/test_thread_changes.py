"""M05-8 criterion 4: ``changes`` with thread parts (decision 6 as amended 2026-12-21: the ``v3``
grammar of ``docs/work/M05-4.md`` decision 8).

The API is replayed (a stub client for 1201 threads); every repository is listed with no default
branch, so its Git part is the ``branch_unusable`` marker: no sync, no Git change. Synthetic values
only.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from brain.connectors.github import CHANGES_PER_BATCH, changes_pass
from brain.core.connector_api import Change, ChangeBatch, Checkpoint, Registry
from brain.testing import connector_contract_values as kit
from brain.testing.fake_fetch import Exchange
from tests.connectors.github.sync_support import (
    issues_url,
    ok,
    org_object,
    org_url,
    pulls_url,
    repo_url,
    repos_url,
    run,
    stub_connector,
    stub_source,
)
from tests.connectors.github.test_thread_policy import TITLES
from tests.connectors.github.thread_support import (
    ALPHA,
    BETA,
    UPDATED,
    issue,
    no_git,
    pull,
    repo,
    thread_stub,
    threads,
)

pytestmark = pytest.mark.anyio
GAMMA = 309


def served(
    listings: dict[int, tuple[list[dict[str, Any]], list[dict[str, Any]]]], times: int = 20
) -> list[Exchange]:
    """``synthetic-org`` listing one repository per key of ``listings`` (no Git part), and their
    thread listings and records (M05-20), each answered up to ``times`` times."""
    values = [no_git(repo(repository_id)) for repository_id in listings]
    found = [ok(org_url(), org_object(), times=times), ok(repos_url(), values, times=times)]
    found += [ok(repo_url(value["id"]), value, times=times) for value in values]  # confirmed
    for repository_id, (issues, pulls) in listings.items():
        found += threads(repository_id, issues, pulls, times=times)
    return found


def standard() -> dict[int, tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
    return {
        ALPHA: ([issue(1)], [pull(2)]),
        BETA: ([issue(1, name="beta")], []),
    }


def ids(changes: Sequence[Change]) -> list[str]:
    return [change.external_id for change in changes]


async def drain(connector: Any, source: Any, value: str | None = None) -> list[ChangeBatch]:
    batches: list[ChangeBatch] = []
    checkpoint = None if value is None else Checkpoint(value)
    while True:
        batch = await connector.changes(source, checkpoint)
        batches.append(batch)
        if batch.complete or len(batches) > 50:
            return batches
        checkpoint = batch.next_checkpoint


async def test_one_pass_order() -> None:
    built = run(served(standard()))
    batch = await built.connector.changes(built.source, None)
    assert ids(batch.changes) == [
        "repo/101",
        "repo/101/issue/1",
        "repo/101/pull/2",
        "repo/205",
        "repo/205/issue/1",
    ]
    assert all(change.kind == "added" for change in batch.changes)
    assert all(change.collection_id == change.external_id[:8] for change in batch.changes)
    assert batch.complete is True
    assert batch.next_checkpoint == Checkpoint("v3:start")
    (pulled,) = (change for change in batch.changes if change.external_id == "repo/101/pull/2")
    assert pulled.path == "synthetic-org/alpha/pull/2"
    assert pulled.title == "synthetic-org/alpha#2: Synthetic pull request 2"
    assert pulled.source_revision is not None
    assert pulled.change_key == f"repo/101/pull/2:{pulled.source_revision}"


async def test_batches_within_a_repository() -> None:
    """A stub client: 1201 threads (issues odd, pull requests even) in one repository."""
    issues = [issue(n) for n in range(1, 1202, 2)]
    pulls = [pull(n) for n in range(2, 1202, 2)]
    stub = thread_stub([no_git(repo(ALPHA))], {ALPHA: (issues, pulls)})
    connector, source = stub_connector(stub), stub_source()
    batches = await drain(connector, source)
    assert [len(batch.changes) for batch in batches] == [500, 500, 202]
    assert [batch.next_checkpoint.value for batch in batches] == [
        "v3:thread:101:499",
        "v3:thread:101:999",
        "v3:start",
    ]
    assert [batch.complete for batch in batches] == [False, False, True]
    reported = [change.external_id for batch in batches for change in batch.changes]
    assert len(reported) == len(set(reported)) == 1202
    numbers = [int(value.rsplit("/", 1)[1]) for value in reported[1:]]
    assert numbers == list(range(1, 1202))


async def test_batches_across_repositories(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(changes_pass, "CHANGES_PER_BATCH", 1)
    built = run(served(standard()))
    batches = await drain(built.connector, built.source)
    assert [ids(batch.changes) for batch in batches] == [
        ["repo/101"],
        ["repo/101/issue/1"],
        ["repo/101/pull/2"],
        ["repo/205"],
        ["repo/205/issue/1"],
    ]
    assert [batch.next_checkpoint.value for batch in batches] == [
        "v3:repo:101",  # right after a repository item
        "v3:thread:101:1",
        "v3:thread:101:2",  # right after its last thread
        "v3:repo:205",
        "v3:start",
    ]
    monkeypatch.setattr(changes_pass, "CHANGES_PER_BATCH", 3)
    again = run(served(standard()))
    second = await drain(again.connector, again.source)
    assert [ids(batch.changes) for batch in second] == [
        ["repo/101", "repo/101/issue/1", "repo/101/pull/2"],
        ["repo/205", "repo/205/issue/1"],
    ]
    assert second[0].next_checkpoint == Checkpoint("v3:thread:101:2")


async def test_listings_only_for_reached_repositories(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(changes_pass, "CHANGES_PER_BATCH", 2)
    listings = {**standard(), GAMMA: ([issue(1, name=f"synthetic-repo-{GAMMA}")], [])}
    built = run(served(listings))
    batch = await built.connector.changes(built.source, None)
    assert ids(batch.changes) == ["repo/101", "repo/101/issue/1"]
    assert batch.next_checkpoint == Checkpoint("v3:thread:101:1")
    for repository_id in (BETA, GAMMA):
        assert issues_url(repository_id) not in built.urls()
        assert pulls_url(repository_id) not in built.urls()


async def test_v1_checkpoints() -> None:
    built = run(served(standard()))
    started = await built.connector.changes(built.source, Checkpoint("v1:start"))
    assert ids(started.changes)[0] == "repo/101"
    assert len(started.changes) == 5
    for value in ("v1:after:101", "v2:after:101:0", "v2:after:101:3"):
        resumed = await built.connector.changes(built.source, Checkpoint(value))
        assert ids(resumed.changes) == [
            "repo/101/issue/1",
            "repo/101/pull/2",
            "repo/205",
            "repo/205/issue/1",
        ], value
        assert resumed.complete is True


@pytest.mark.parametrize(
    "value",
    [
        "v4:start",
        "v2:after:07:1",
        "v2:after:1:07",
        "v2:after:1",
        "v2:after:1:-1",
        "v3:thread:101:07",
        "v3:thread:101",
        "v" * 4096,
    ],
    ids=[
        "v4",
        "id-zero",
        "number-zero",
        "short",
        "negative",
        "thread-zero",
        "thread-short",
        "4096",
    ],
)
async def test_malformed_checkpoint_starts_pass(value: str) -> None:
    built = run(served(standard()))
    batch = await built.connector.changes(built.source, Checkpoint(value))
    assert ids(batch.changes)[:2] == ["repo/101", "repo/101/issue/1"]
    assert len(batch.changes) == 5


async def test_thread_resume_continues_after_number() -> None:
    built = run(served(standard()))
    batch = await built.connector.changes(built.source, Checkpoint("v3:thread:101:1"))
    assert ids(batch.changes) == ["repo/101/pull/2", "repo/205", "repo/205/issue/1"]


async def test_replay_same_keys() -> None:
    first = run(served(standard()))
    second = run(served(standard()))
    one = await first.connector.changes(first.source, None)
    two = await second.connector.changes(second.source, None)
    assert one == two
    assert [c.change_key for c in one.changes] == [c.change_key for c in two.changes]


async def test_new_comment_new_key() -> None:
    before = run(served({ALPHA: ([issue(1)], [])}))
    after = run(served({ALPHA: ([issue(1, updated_at="2026-05-09T10:00:00Z", comments=1)], [])}))
    old = (await before.connector.changes(before.source, None)).changes[1]
    new = (await after.connector.changes(after.source, None)).changes[1]
    assert old.external_id == new.external_id == "repo/101/issue/1"
    assert old.change_key != new.change_key
    assert old.source_revision != new.source_revision


async def test_unchanged_same_key() -> None:
    built = run(served({ALPHA: ([issue(1, updated_at=UPDATED)], [])}))
    first = await built.connector.changes(built.source, None)
    second = await built.connector.changes(built.source, None)
    assert first.changes == second.changes


async def test_never_reports_deleted() -> None:
    built = run(served({ALPHA: ([issue(1), issue(3)], [])}))
    await built.connector.changes(built.source, None)
    later = run(served({ALPHA: ([issue(3)], [])}))
    batch = await later.connector.changes(later.source, None)
    assert ids(batch.changes) == ["repo/101", "repo/101/issue/3"]
    assert all(change.kind == "added" for change in batch.changes)
    found = await later.connector.discover(later.source)
    listed = {item.ref.external_id for item in found.items}
    assert "repo/101/issue/1" not in listed
    assert "repo/101/issue/3" in listed


def _checked(connector: Any) -> Any:
    registry = Registry()
    registry.register("github", lambda: connector)
    return registry.get("github")()


async def test_values_pass_kit_rules() -> None:
    titled = [issue(n, title=title) for n, title in enumerate(TITLES, start=1)]
    pulls = [pull(100, title=TITLES[0])]
    built = run(served({ALPHA: (titled, pulls)}))
    batch = await built.connector.changes(built.source, None)
    changes, checkpoint, _ = kit.change_batch(batch)
    kit.batch_text(changes, checkpoint)
    found = await built.connector.discover(built.source)
    kit.discovery(found)
    kit.discovery_text(found)
    collections = {c.external_id for c in found.collections}
    assert {item.collection_id for item in found.items} <= collections
    assert {change.collection_id for change in changes} <= collections
    checked = _checked(built.connector)
    assert len((await checked.discover(built.source)).items) == len(found.items)
    rechecked = await checked.changes(built.source, None)
    assert len(rechecked.changes) == len(TITLES) + 2
    assert CHANGES_PER_BATCH == 500
