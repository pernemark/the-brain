"""M05-3 criterion 4: ids, paths, titles, links, revisions and renames (decision 5)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from brain.connectors.github import repository_policy as repos
from brain.connectors.github.sync_config_policy import parse_settings
from brain.core.connector_api import (
    Change,
    DiscoveredItem,
    FetchedItem,
    ItemGone,
    ItemRef,
    text_ok,
)
from tests.connectors.github.sync_support import (
    ORG2,
    ORG2_ID,
    TWO_ORGS,
    config,
    ok,
    org_exchanges,
    record,
    repo_url,
    run,
)

pytestmark = pytest.mark.anyio
WEB = "https://github.com"
GHES_WEB = "https://ghes.example.test:8443"
START = datetime(2026, 6, 1, tzinfo=UTC)


@pytest.mark.parametrize("repository_id", [1, 7, 1001, 2**63 - 1])
def test_external_id_round_trip(repository_id: int) -> None:
    value = repos.external_id(repository_id)
    assert value == f"repo/{repository_id}"
    assert repos.parse_external_id(value) == repository_id


REFUSED_IDS = [
    "repo/07",
    "repo/+7",
    "repo/\uff17",
    "repo/7/",
    "repo/0",
    "repo/-7",
    "repo/",
    "repo/7 ",
    "repo/7\n",
    "Repo/7",
    "repo/synthetic-org/synthetic-repo",
    f"repo/{2**63}",
    "file/1",
    "",
]


@pytest.mark.parametrize("value", REFUSED_IDS)
def test_external_id_refused(value: str) -> None:
    assert repos.parse_external_id(value) is None


def test_external_id_refuses_other_types() -> None:
    for value in (7, None, b"repo/7"):
        assert repos.parse_external_id(value) is None
    with pytest.raises(ValueError, match="not a valid"):
        repos.external_id(0)


def test_path_and_title() -> None:
    described = repos.describe(record(1001), 1001, WEB)
    assert described.usable is True
    assert described.external_id == "repo/1001"
    assert described.path == "synthetic-org/synthetic-repo-1001"
    assert described.label == "synthetic-org/synthetic-repo-1001"
    assert described.link == "https://github.com/synthetic-org/synthetic-repo-1001"
    assert ItemRef(described.external_id, described.path, described.revision).path == described.path
    for name in (".github", "a.b_c-d", "x" * 100, "_", "-"):
        found = repos.describe(record(1001, name), 1001, WEB)
        assert found.usable is True
        assert found.path == f"synthetic-org/{name}"


UNUSABLE: dict[str, dict[str, Any]] = {
    "name-nul": {"name": "synthetic\x00repo"},
    "name-surrogate": {"name": "synthetic\ud800repo"},
    "name-101": {"name": "x" * 101},
    "name-dots-2": {"name": ".."},
    "name-dots-3": {"name": "..."},
    "name-dot": {"name": "."},
    "name-fullwidth": {"name": "synthetic-\uff41"},
    "name-division-slash": {"name": "synthetic\u2215repo"},
    "name-not-str": {"name": 7},
    "name-missing": {"name": None},
    "name-slash": {"name": "a/b"},
    "login-nul": {"owner": {"login": "synthetic\x00org", "id": 500}},
    "login-surrogate": {"owner": {"login": "synthetic\udc00org", "id": 500}},
    "login-40": {"owner": {"login": "a" * 40, "id": 500}},
    "login-dots": {"owner": {"login": "..", "id": 500}},
    "login-fullwidth": {"owner": {"login": "synthetic-\uff41", "id": 500}},
    "login-not-str": {"owner": {"login": 7, "id": 500}},
}


@pytest.mark.parametrize("changes", UNUSABLE.values(), ids=UNUSABLE.keys())
async def test_unusable_names_skipped(changes: dict[str, Any]) -> None:
    value = record(1001) | changes
    other = record(1002, disabled=True)  # no Git part (M05-4)
    built = run([*org_exchanges([value, other]), *org_exchanges([value, other])])
    found = await built.connector.discover(built.source)
    assert found.items[0] == DiscoveredItem(
        ItemRef("repo/1001", "repositories/1001"), "repo/1001", "skipped", "name_unusable"
    )
    assert found.collections[0].name == "repository 1001"
    by_id = {item.ref.external_id: item for item in found.items}
    assert by_id["repo/1002"].status == "available"
    batch = await built.connector.changes(built.source, None)
    assert [change.external_id for change in batch.changes] == ["repo/1002"]
    for text in (found.items[0].ref.path, found.collections[0].name):
        assert text_ok(text, 4096)


async def test_unusable_name_fetch_is_gone() -> None:
    built = run([ok(repo_url(1001), record(1001, ".."))])
    with pytest.raises(ItemGone):
        await built.connector.fetch(built.source, ItemRef("repo/1001"))


def test_canonical_link_normal_form() -> None:
    assert (
        repos.describe(record(7), 7, WEB).link
        == "https://github.com/synthetic-org/synthetic-repo-7"
    )
    ghes = repos.describe(record(7), 7, GHES_WEB).link
    assert ghes == "https://ghes.example.test:8443/synthetic-org/synthetic-repo-7"
    for api_url, origin in (
        ("https://api.github.com", "https://github.com"),
        ("https://ghes.example.test/api/v3", "https://ghes.example.test"),
        ("https://ghes.example.test:8443/api/v3", "https://ghes.example.test:8443"),
    ):
        settings = parse_settings(config(api_url=api_url))
        assert settings.web_origin == origin
        link = repos.describe(record(7), 7, settings.web_origin).link
        assert link is not None
        assert ":443" not in link
        assert link == link.strip()
        assert link.startswith(origin + "/")
        # The contract's own URL rules accept it.
        FetchedItem(ItemRef("repo/7"), "state:x", b"", "text/plain", "t", "a/b", link, None, START)


REVISION_CHANGES: dict[str, Any] = {
    "id": 1002,
    "owner.login": {"login": "synthetic-org-renamed", "id": 500, "type": "Organization"},
    "name": "synthetic-other",
    "description": "Another synthetic description",
    "default_branch": "trunk",
    "visibility": "internal",
    "private": False,
    "archived": True,
    "disabled": True,
    "updated_at": "2026-05-02T10:00:00Z",
    "pushed_at": "2026-05-02T10:00:00Z",
}


def test_revision_stable_and_sensitive() -> None:
    base = record(1001)
    reordered = dict(reversed(list(base.items())))
    assert repos.revision(base) == repos.revision(reordered)
    assert repos.revision(base).startswith("state:")
    assert len(repos.revision(base)) == len("state:") + 64 + len(":") + 64
    for field, value in REVISION_CHANGES.items():
        key = "owner" if field == "owner.login" else field
        assert repos.revision(base | {key: value}) != repos.revision(base), field
    for unlisted in ({"html_url": "https://example.test/x"}, {"stargazers_count": 9}):
        assert repos.revision(base | unlisted) == repos.revision(base)
    # The owner's id is an access fact only (M05-18): the first digest does not hold it.
    moved = repos.revision(base | {"owner": {**base["owner"], "id": 501}})
    assert moved.rpartition(":")[0] == repos.revision(base).rpartition(":")[0]
    missing = dict(base)
    del missing["pushed_at"]
    assert repos.revision(missing) == repos.revision(base | {"pushed_at": None})


def _change(value: dict[str, Any]) -> Change:
    described = repos.describe(value, value["id"], WEB)
    return Change(
        "added",
        described.external_id,
        f"{described.external_id}:{described.revision}",
        described.path,
        described.revision,
        described.label,
        described.external_id,
    )


async def _changes_of(value: dict[str, Any], settings: dict[str, Any] | None = None) -> Change:
    value = value | {"disabled": True}  # no Git part (M05-4): the repository change only
    login = value["owner"]["login"]
    org_id = value["owner"]["id"]
    if settings is None:
        built = run(org_exchanges([value], login, org_id))
    else:
        built = run(
            [*org_exchanges([], "synthetic-org", 500), *org_exchanges([value], login, org_id)],
            settings=settings,
        )
    batch = await built.connector.changes(built.source, None)
    (change,) = batch.changes
    return change


async def test_rename_keeps_id() -> None:
    before = await _changes_of(record(1001, "synthetic-a"))
    after = await _changes_of(record(1001, "synthetic-b", updated_at="2026-05-02T10:00:00Z"))
    assert before.external_id == after.external_id == "repo/1001"
    assert (before.path, after.path) == ("synthetic-org/synthetic-a", "synthetic-org/synthetic-b")
    assert after.title == "synthetic-org/synthetic-b"
    assert before.change_key != after.change_key
    renamed = record(1001, "synthetic-b")
    assert repos.describe(renamed, 1001, WEB).link == "https://github.com/synthetic-org/synthetic-b"


async def test_transfer_between_configured_orgs_keeps_id() -> None:
    before = await _changes_of(record(1001))
    moved = record(1001, owner=ORG2, owner_id=ORG2_ID, updated_at="2026-05-02T10:00:00Z")
    after = await _changes_of(moved, config(orgs=TWO_ORGS))
    assert before.external_id == after.external_id == "repo/1001"
    assert after.collection_id == "repo/1001"
    assert after.path == "synthetic-org-2/synthetic-repo-1001"
    assert before.change_key != after.change_key
    assert repos.describe(moved, 1001, WEB).link == (
        "https://github.com/synthetic-org-2/synthetic-repo-1001"
    )


async def test_rename_and_back() -> None:
    first = await _changes_of(record(1001, "synthetic-a"))
    middle = await _changes_of(record(1001, "synthetic-b", updated_at="2026-05-02T10:00:00Z"))
    back = await _changes_of(record(1001, "synthetic-a", updated_at="2026-05-03T10:00:00Z"))
    assert len({first.change_key, middle.change_key, back.change_key}) == 3
    assert back.path == first.path
    assert _change(record(1001, "synthetic-a", disabled=True)).change_key == first.change_key
