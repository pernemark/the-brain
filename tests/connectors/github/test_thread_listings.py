"""M05-8 criterion 2: listing issues and pull requests (decisions 2 and 3).

The API is replayed (or, where named, a stub client stands in); every repository is listed with
no default branch, so its Git part is the ``branch_unusable`` marker and no mirror is needed.
Synthetic values only.
"""

from __future__ import annotations

from typing import Any

import pytest

from brain.connectors.github import (
    MAX_THREADS,
    ListingIncomplete,
    ListingInvalid,
    ScopeMismatch,
)
from brain.connectors.github import thread_policy as threads_policy
from brain.connectors.github.inventory import Repository
from brain.connectors.github.sync_config_policy import parse_settings
from brain.connectors.github.thread_listings import Tally, repository_threads
from tests.connectors.github.sync_support import (
    API,
    ORG2,
    ORG2_ID,
    TWO_ORGS,
    config,
    issues_url,
    org_exchanges,
    pulls_url,
    run,
    stub_connector,
    stub_source,
)
from tests.connectors.github.thread_support import (
    ALPHA,
    BETA,
    discover_exchanges,
    issue,
    no_git,
    pull,
    pull_in_issues,
    repo,
    thread_stub,
    threads,
)

pytestmark = pytest.mark.anyio
QUERY = "state=all&sort=created&direction=asc&per_page=100"


def thread_items(found: Any) -> dict[str, Any]:
    return {
        item.ref.external_id: item
        for item in found.items
        if "/issue/" in item.ref.external_id or "/pull/" in item.ref.external_id
    }


async def test_discover_lists_threads() -> None:
    alpha = no_git(repo(ALPHA))
    beta = no_git(repo(BETA, owner=ORG2, owner_id=ORG2_ID))
    beta_issue = issue(1, owner=ORG2, name="beta")
    beta_pull = pull(4, BETA, owner=ORG2, name="beta")
    exchanges = [
        *org_exchanges([alpha]),
        *org_exchanges([beta], ORG2, ORG2_ID),
        *threads(ALPHA, [issue(1), pull_in_issues(2), issue(3)], [pull(2)]),
        *threads(BETA, [beta_issue], [beta_pull]),
    ]
    built = run(exchanges, settings=config(orgs=TWO_ORGS))
    found = await built.connector.discover(built.source)
    items = thread_items(found)
    assert sorted(items) == [
        "repo/101/issue/1",
        "repo/101/issue/3",
        "repo/101/pull/2",
        "repo/205/issue/1",
        "repo/205/pull/4",
    ]
    ids = [item.ref.external_id for item in found.items]
    assert len(ids) == len(set(ids))
    collections = {collection.external_id for collection in found.collections}
    for external_id, item in items.items():
        repository = external_id.split("/")[1]
        assert item.collection_id == f"repo/{repository}"
        assert item.collection_id in collections
        assert item.status == "available"
        assert item.reason is None
        assert item.ref.source_revision is not None
        assert item.ref.source_revision.startswith("state:")
    assert items["repo/101/issue/1"].ref.path == "synthetic-org/alpha/issues/1"
    assert items["repo/101/pull/2"].ref.path == "synthetic-org/alpha/pull/2"
    assert items["repo/205/pull/4"].ref.path == "synthetic-org-2/beta/pull/4"
    assert items["repo/205/pull/4"].ref.source_revision == threads_policy.revision(
        "pull", beta_pull
    )
    urls = built.urls()
    assert f"{API}/repositories/101/issues?{QUERY}" in urls
    assert f"{API}/repositories/101/pulls?{QUERY}" in urls
    assert f"{API}/repositories/205/issues?{QUERY}" in urls
    assert f"{API}/repositories/205/pulls?{QUERY}" in urls
    built.transport.assert_all_used()


async def test_pull_request_in_issue_listing_not_an_issue() -> None:
    built = run(discover_exchanges([repo(ALPHA)], {ALPHA: ([pull_in_issues(2)], [pull(2)])}))
    items = thread_items(await built.connector.discover(built.source))
    assert list(items) == ["repo/101/pull/2"]


async def test_has_issues_false_reads_no_issue_listing() -> None:
    value = no_git(repo(ALPHA, has_issues=False))
    built = run([*org_exchanges([value]), *threads(ALPHA, (), [pull(2)], with_issues=False)])
    items = thread_items(await built.connector.discover(built.source))
    assert list(items) == ["repo/101/pull/2"]
    assert issues_url(ALPHA) not in built.urls()
    assert pulls_url(ALPHA) in built.urls()
    built.transport.assert_all_used()


@pytest.mark.parametrize("has_issues", ["missing", "false", 0, None], ids=str)
async def test_has_issues_not_bool_reads_listing(has_issues: Any) -> None:
    value = no_git(repo(ALPHA))
    if has_issues != "missing":
        value["has_issues"] = has_issues
    built = run([*org_exchanges([value]), *threads(ALPHA, [issue(1)], [])])
    items = thread_items(await built.connector.discover(built.source))
    assert list(items) == ["repo/101/issue/1"]
    assert issues_url(ALPHA) in built.urls()
    built.transport.assert_all_used()


async def test_disabled_and_unusable_repository_read_no_threads() -> None:
    disabled = no_git(repo(ALPHA, disabled=True))
    unusable = no_git(repo(BETA, name="bad name!"))
    built = run(org_exchanges([disabled, unusable]))
    found = await built.connector.discover(built.source)
    assert thread_items(found) == {}
    for url in built.urls():
        assert "/issues" not in url
        assert "/pulls" not in url
    (skipped,) = (item for item in found.items if item.ref.external_id == "repo/205")
    assert (skipped.status, skipped.reason) == ("skipped", "name_unusable")
    built.transport.assert_all_used()
    again = run(org_exchanges([disabled, unusable]))
    batch = await again.connector.changes(again.source, None)
    assert [change.external_id for change in batch.changes] == ["repo/101"]
    assert again.urls() == built.urls()


async def test_pull_of_other_repository() -> None:
    other = pull(2, BETA)
    built = run(discover_exchanges([repo(ALPHA)], {ALPHA: ([], [other])}))
    with pytest.raises(ScopeMismatch) as raised:
        await built.connector.discover(built.source)
    assert raised.value.__context__ is None
    missing = pull(2)
    del missing["base"]
    again = run(discover_exchanges([repo(ALPHA)], {ALPHA: ([], [missing])}))
    with pytest.raises(ScopeMismatch):
        await again.connector.changes(again.source, None)


INVALID: dict[str, Any] = {
    "missing": {},
    "true": {"number": True},
    "str": {"number": "7"},
    "zero": {"number": 0},
    "too-large": {"number": 2**63},
    "list": ["not", "an", "object"],
}


@pytest.mark.parametrize("kind", ["issue", "pull"])
@pytest.mark.parametrize("entry", INVALID.values(), ids=INVALID.keys())
async def test_entry_without_valid_number(kind: str, entry: Any) -> None:
    """A stub client: the real client refuses a non-object entry itself (``ApiError``)."""
    if isinstance(entry, dict):
        base = issue(9) if kind == "issue" else pull(9)
        del base["number"]
        entry = base | entry
    listings: dict[int, tuple[Any, Any]] = {
        ALPHA: ([issue(1), entry], []) if kind == "issue" else ([], [pull(2), entry])
    }
    stub = thread_stub([no_git(repo(ALPHA))], listings)
    with pytest.raises(ListingInvalid):
        await stub_connector(stub).discover(stub_source())
    with pytest.raises(ListingInvalid):
        await stub_connector(stub).changes(stub_source(), None)


async def test_number_clash() -> None:
    built = run(discover_exchanges([repo(ALPHA)], {ALPHA: ([issue(3)], [pull(3)])}))
    with pytest.raises(ListingInvalid):
        await built.connector.discover(built.source)


async def test_duplicate_keeps_last() -> None:
    first, last = issue(3, title="first"), issue(3, title="last", state="closed")
    built = run(discover_exchanges([repo(ALPHA)], {ALPHA: ([first, last], [])}))
    items = thread_items(await built.connector.discover(built.source))
    assert list(items) == ["repo/101/issue/3"]
    assert items["repo/101/issue/3"].ref.source_revision == threads_policy.revision("issue", last)
    again = run(discover_exchanges([repo(ALPHA)], {ALPHA: ([first, last], [])}))
    batch = await again.connector.changes(again.source, None)
    (change,) = (c for c in batch.changes if c.external_id == "repo/101/issue/3")
    assert change.title == "synthetic-org/alpha#3: last"


def _minimal(start: int, count: int) -> tuple[dict[str, Any], ...]:
    return tuple({"number": number} for number in range(start, start + count))


async def test_bound() -> None:
    """A stub client: the bound itself is accepted, one more thread is incomplete, in one
    listing and across two repositories."""
    accepted = thread_stub([no_git(repo(ALPHA))], {ALPHA: (_minimal(1, MAX_THREADS), ())})
    entry = Repository(ALPHA, no_git(repo(ALPHA)))
    listed = await repository_threads(accepted, parse_settings(config()), entry)
    assert len(listed) == MAX_THREADS
    Tally().add(MAX_THREADS)  # the discover tally accepts the bound itself
    small = thread_stub([no_git(repo(ALPHA))], {ALPHA: (_minimal(1, 3), ())})
    assert len(thread_items(await stub_connector(small).discover(stub_source()))) == 3
    over = thread_stub([no_git(repo(ALPHA))], {ALPHA: (_minimal(1, MAX_THREADS + 1), ())})
    with pytest.raises(ListingIncomplete):
        await stub_connector(over).discover(stub_source())
    split = thread_stub(
        [no_git(repo(ALPHA)), no_git(repo(BETA))],
        {ALPHA: (_minimal(1, 1), ()), BETA: (_minimal(1, MAX_THREADS), ())},
    )
    with pytest.raises(ListingIncomplete):
        await stub_connector(split).discover(stub_source())
