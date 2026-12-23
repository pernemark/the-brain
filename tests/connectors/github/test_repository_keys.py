"""M05-16 criteria 1 and 6: the key of a repository change, chosen from the item's known entry.

Synthetic data only; the known-items view is the kit's (or a raising one)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

from brain.connectors.github import changes_pass, pass_policy
from brain.core.connector_api import (
    REFUSED_PREFIX,
    Change,
    Checkpoint,
    KnownItem,
    KnownItems,
    KnownItemsUnavailable,
)
from brain.core.connector_known import no_known_items
from tests.connectors.github.git_support import (
    checks,
    git,  # noqa: F401
    git_run,
    git_url,
    name_of,
    repository,
    served,
)
from tests.connectors.github.sync_support import org_exchanges, record, run
from tests.connectors.github.test_change_keys import Counting, expected, rig, viewed

pytestmark = pytest.mark.anyio

ID = "repo/1001"
NOW = "state:" + "1" * 64
OTHER = "state:" + "2" * 64
BASE = f"{ID}:{NOW}"
LAST = f"{ID}:{OTHER}"
RECONCILED = "reconcile:00000000-0000-4000-8000-000000000001:changed"


def known(revision: str | None, key: str | None, *, deleted: bool = False) -> KnownItem:
    return KnownItem(ID, "synthetic-org/synthetic", deleted, revision, key)


# --- criterion 1 -----------------------------------------------------------------------------


def test_an_unknown_item_has_the_base_key() -> None:
    assert pass_policy.repository_key(BASE, NOW, None) == BASE


@pytest.mark.parametrize("key", [BASE, RECONCILED, "gh2:" + "3" * 64])
def test_a_live_item_at_the_revision_keeps_its_key(key: str) -> None:
    assert pass_policy.repository_key(BASE, NOW, known(NOW, key)) == key


@pytest.mark.parametrize(
    "entry",
    [
        known(OTHER, LAST),  # another revision
        known(OTHER, BASE),
        known(None, LAST),  # no revision
        known(NOW, None),  # no key
        known(NOW, BASE, deleted=True),
        known(NOW, RECONCILED, deleted=True),
        known(OTHER, LAST, deleted=True),
        known(NOW, REFUSED_PREFIX + "4" * 64),  # reserved to the core
        known(OTHER, REFUSED_PREFIX + "4" * 64),
    ],
)
def test_anything_else_is_chained(entry: KnownItem) -> None:
    key = pass_policy.repository_key(BASE, NOW, entry)
    assert key == expected(BASE, entry.change_key)
    assert key.startswith("gh2:")
    assert key not in (BASE, entry.change_key)


def test_two_previous_keys_give_two_keys() -> None:
    keys = {pass_policy.repository_key(BASE, NOW, known(OTHER, k)) for k in (LAST, RECONCILED)}
    assert len(keys) == 2


# --- criterion 6 -----------------------------------------------------------------------------


@pytest.mark.parametrize("error", [KnownItemsUnavailable(), RuntimeError("synthetic")])
async def test_a_raising_view_gives_no_batch(error: Exception) -> None:
    built = run(org_exchanges([record(1001, disabled=True)]))
    with pytest.raises(type(error)):
        await built.connector.changes(viewed(built.source, Counting(error)), None)


async def test_the_default_view_gives_no_batch() -> None:
    built = run(org_exchanges([record(1001, disabled=True)]))
    source = replace(built.source, known=no_known_items(built.source.id))
    with pytest.raises(KnownItemsUnavailable):
        await built.connector.changes(source, None)


async def test_one_checkpoint_read_twice_with_one_lookup_each() -> None:
    """Four repositories: unchanged, at another revision, deleted and unknown."""
    ids = [1001, 1002, 1003, 1004]
    records = [record(n, disabled=True) for n in ids]
    first = run(org_exchanges(records))
    described = {
        c.external_id: c for c in (await first.connector.changes(first.source, None)).changes
    }
    same, moved, gone, new = (f"repo/{n}" for n in ids)
    view = Counting()
    view.entries = {
        same: KnownItem(same, "a", False, described[same].source_revision, RECONCILED),
        moved: KnownItem(moved, "b", False, OTHER, "synthetic"),
        gone: KnownItem(gone, "c", True, described[gone].source_revision, RECONCILED),
    }
    built = run([*org_exchanges(records), *org_exchanges(records)])
    source = viewed(built.source, view)
    one = await built.connector.changes(source, None)
    two = await built.connector.changes(source, None)
    assert one == two
    assert view.lookups == [(same, moved, gone, new)] * 2
    keys = {c.external_id: c.change_key for c in one.changes}
    assert keys == {
        same: RECONCILED,
        moved: expected(described[moved].change_key, "synthetic"),
        gone: expected(described[gone].change_key, RECONCILED),
        new: described[new].change_key,
    }
    for change in one.changes:  # only the key differs
        base = described[change.external_id].change_key
        assert replace(change, change_key=base) == described[change.external_id]


@pytest.mark.usefixtures("git")
async def test_git_and_repository_ids_share_one_lookup(tmp_path: Path) -> None:
    """A batch that lists one repository's files and then reports the next repository."""
    records = [record(1001), record(1002, disabled=True)]
    await repository(tmp_path / "1001.git", [{b"a.md": b"a\n"}])
    remotes = {git_url(name_of(1001)): tmp_path / "1001.git"}
    exchanges = [*served(*records), *checks(records[1])]  # the last: its confirmation (M05-20)
    built = git_run(tmp_path, exchanges, remotes, source_id=uuid4())
    view = Counting()
    source = viewed(built.source, view)
    synced = await built.connector.changes(source, None)
    assert view.lookups == [("repo/1001",)]
    listed = await built.connector.changes(source, synced.next_checkpoint)
    assert listed.complete
    ids = tuple(c.external_id for c in listed.changes)
    assert ids[-1] == "repo/1002"
    assert len(ids) == 3
    assert view.lookups[1:] == [ids]
    again = await built.connector.changes(source, synced.next_checkpoint)
    assert again == listed


async def test_no_change_needs_no_view() -> None:
    changes: list[Change] = []
    assert await changes_pass.chain_keys(KnownItems(), changes, []) == []


@pytest.mark.usefixtures("git")
async def test_a_batch_without_such_a_change_makes_no_lookup(tmp_path: Path) -> None:
    await repository(tmp_path / "1001.git", [{b"a.md": b"a\n"}])
    built = rig(tmp_path)
    view = Counting()
    batch = await built.connector.changes(viewed(built.source, view), Checkpoint("v3:repo:1001"))
    assert not batch.changes
    assert view.lookups == []
