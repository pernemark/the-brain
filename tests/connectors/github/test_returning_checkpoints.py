"""M05-17 criteria 1 and 7: the key of a thread change, the ``:full`` checkpoints and the full Git
list of a returned repository, batch by batch.

Synthetic repositories through the real mirror store's local transport; the API replayed; the
known-items view is the kit's (or a raising one)."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.connectors.github import changes_pass, pass_policy
from brain.connectors.github import git_path_policy as paths
from brain.core.connector_api import (
    REFUSED_PREFIX,
    ChangeBatch,
    Checkpoint,
    KnownItem,
    KnownItemsUnavailable,
    Source,
)
from brain.testing.fake_git import add_commits
from tests.connectors.github.git_support import (
    GitRig,
    drain,
    git,  # noqa: F401
    repository,
)
from tests.connectors.github.test_change_keys import (
    REPO,
    Counting,
    expected,
    file_id,
    rig,
    viewed,
    with_threads,
)

pytestmark = pytest.mark.anyio

ITEM = f"repo/{REPO}"
ISSUE = f"{ITEM}/issue/1"
SHA, SHA2 = "a" * 40, "b" * 64
OTHER = "state:" + "2" * 64
RECONCILED = "reconcile:00000000-0000-4000-8000-000000000001:deleted"


def entry(external_id: str, revision: str | None, key: str | None, *, deleted: bool) -> KnownItem:
    return KnownItem(external_id, "synthetic", deleted, revision, key)


# --- criterion 1 -----------------------------------------------------------------------------


@pytest.mark.usefixtures("git")
async def test_thread_key_branches(tmp_path: Path) -> None:
    await repository(tmp_path / f"{REPO}.git", [{b"a.md": b"a\n"}])
    built = with_threads(tmp_path)
    at = Checkpoint(f"v3:thread:{REPO}:0")

    async def issue_key(known: KnownItem | None) -> tuple[str, str]:
        view = Counting()
        view.entries = {} if known is None else {ISSUE: known}
        batch = await built.connector.changes(viewed(built.source, view), at)
        assert view.lookups == [(ISSUE, f"{ITEM}/pull/2")]
        (change,) = (c for c in batch.changes if c.external_id == ISSUE)
        assert change.source_revision is not None
        return change.change_key, change.source_revision

    base, now = await issue_key(None)
    assert base == f"{ISSUE}:{now}"
    for kept in (base, RECONCILED, "gh2:" + "3" * 64):
        assert (await issue_key(entry(ISSUE, now, kept, deleted=False)))[0] == kept
    for known in (
        entry(ISSUE, now, base, deleted=True),
        entry(ISSUE, now, RECONCILED, deleted=True),
        entry(ISSUE, OTHER, base, deleted=False),
        entry(ISSUE, None, base, deleted=False),
        entry(ISSUE, now, None, deleted=False),
        entry(ISSUE, now, REFUSED_PREFIX + "4" * 64, deleted=False),
    ):
        assert (await issue_key(known))[0] == expected(base, known.change_key)


GIT_FORMS = [f"v3:git:7:{old}:{new}" for old, new in ((SHA, SHA2), ("-", SHA), (SHA, "-"))]


@pytest.mark.parametrize("text", ["v3:repo:7", *(f"{g}:{n}" for g in GIT_FORMS for n in (0, 12))])
def test_full_forms_round_trip(text: str) -> None:
    plain, full = pass_policy.parse(text), pass_policy.parse(f"{text}:full")
    assert not plain.full
    assert full.full
    assert (full.kind, full.repository_id, full.old, full.new, full.count) == (
        plain.kind,
        plain.repository_id,
        plain.old,
        plain.new,
        plain.count,
    )
    assert pass_policy.checkpoint_of(plain) == text
    assert pass_policy.checkpoint_of(full) == f"{text}:full"


@pytest.mark.parametrize(
    ("text", "written"),
    [
        ("v3:start", "v3:start"),
        ("v3:thread:7:3", "v3:thread:7:3"),
        ("v1:after:7", "v3:repo:7"),
        ("v2:after:7:3", "v3:repo:7"),
    ],
)
def test_other_forms_parse_as_before(text: str, written: str) -> None:
    position = pass_policy.parse(text)
    assert not position.full
    assert pass_policy.checkpoint_of(position) == written


@pytest.mark.parametrize(
    "text",
    [
        "v3:start:full",
        "v3:thread:7:3:full",
        "v1:after:7:full",
        "v2:after:7:3:full",
        "v3:repo:7:full:full",
        f"v3:git:7:{SHA}:{SHA}:0:full:full",
        "v3:repo:7:Full",
        "v3:repo:7:",
        "v3:repo:7:full\n",
        "v3:repo:0:full",
        f"v3:git:7:{SHA}:{SHA}:0:part",
        f"v3:git:7:{SHA}:{SHA}:full",
        "v3:git:7:-:-:0:full",
    ],
)
def test_any_other_suffix_starts_a_pass(text: str) -> None:
    assert pass_policy.parse(text) == pass_policy.STARTED


@pytest.mark.parametrize("text", ["v3:repo:7", f"v3:git:7:{SHA}:{SHA}:0"])
def test_only_a_deleted_item_before_its_git_list_is_marked(text: str) -> None:
    gone = entry("repo/7", OTHER, "synthetic", deleted=True)
    live = entry("repo/7", OTHER, "synthetic", deleted=False)
    assert pass_policy.returned_checkpoint(text, gone) == f"{text}:full"
    assert pass_policy.returned_checkpoint(text, live) == text
    assert pass_policy.returned_checkpoint(text, None) == text
    for later in ("v3:thread:7:0", f"v3:git:7:{SHA}:{SHA}:1", "v3:start"):
        assert pass_policy.returned_checkpoint(later, gone) == later


# --- criterion 7 -----------------------------------------------------------------------------


class FailsAt(Counting):
    """The kit's view, whose ``number``-th lookup raises ``error``."""

    def __init__(self, number: int, error: Exception) -> None:
        super().__init__()
        self.number, self.failure = number, error

    async def lookup(self, external_ids: tuple[str, ...]) -> dict[str, KnownItem]:
        self.error = self.failure if len(self.lookups) + 1 == self.number else None
        return await super().lookup(external_ids)


async def returned(built: GitRig, view: Counting) -> tuple[Source, Checkpoint]:
    """The repository listed once, then deleted by reconcile and back, unmoved: the source with
    ``view``, and the checkpoint the batch that reports it ends at."""
    await drain(built.connector, built.source)
    before = Counting()
    before.entries = {ITEM: entry(ITEM, OTHER, RECONCILED, deleted=True)}
    batch = await built.connector.changes(viewed(built.source, before), None)
    assert before.lookups == [(ITEM,)]
    view.entries = {ITEM: entry(ITEM, batch.changes[0].source_revision, "gh2:x", deleted=False)}
    return viewed(built.source, view), batch.next_checkpoint


@pytest.mark.usefixtures("git")
async def test_full_pages_look_up_and_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {b"a.md": b"a\n", b"b.md": b"b\n", b"c.md": b"c\n"}
    (head,) = await repository(tmp_path / f"{REPO}.git", [files])
    built = with_threads(tmp_path)
    view = Counting()
    source, checkpoint = await returned(built, view)
    assert checkpoint.value == f"v3:git:{REPO}:{head}:{head}:0:full"
    monkeypatch.setattr(changes_pass, "CHANGES_PER_BATCH", 2)
    values: list[str] = []
    ids: list[str] = []
    while True:
        view.lookups.clear()
        batch = await built.connector.changes(source, checkpoint)
        reported = tuple(c.external_id for c in batch.changes)
        first = [(ITEM,)] if checkpoint.value.endswith(":0:full") else []
        assert view.lookups == [*first, reported]
        assert await built.connector.changes(source, checkpoint) == batch
        ids += reported
        if batch.complete:
            break
        checkpoint = batch.next_checkpoint
        values.append(checkpoint.value)
    commit = paths.commit_id(REPO, head)
    assert ids == [*(file_id(path) for path in files), commit, ISSUE, f"{ITEM}/pull/2"]
    assert values == [f"v3:git:{REPO}:{head}:{head}:{n}:full" for n in (2, 4)]


@pytest.mark.usefixtures("git")
@pytest.mark.parametrize("state", ["deleted", "unknown"])
async def test_an_item_still_not_live_gets_the_ordinary_list(tmp_path: Path, state: str) -> None:
    path = tmp_path / f"{REPO}.git"
    (old,) = await repository(path, [{b"a.md": b"a\n", b"b.md": b"b\n"}])
    built = rig(tmp_path)
    await drain(built.connector, built.source)
    (new,) = await add_commits(path, [{b"b.md": b"b, edited\n"}])
    synced = await built.connector.changes(built.source, Checkpoint(f"v3:repo:{REPO}:full"))
    assert synced.next_checkpoint.value == f"v3:git:{REPO}:{old}:{new}:0:full"
    view = Counting()
    if state == "deleted":
        view.entries = {ITEM: entry(ITEM, OTHER, RECONCILED, deleted=True)}

    async def page(number: int) -> ChangeBatch:
        source = viewed(built.source, view)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(changes_pass, "CHANGES_PER_BATCH", 1)
            value = f"v3:git:{REPO}:{old}:{new}:{number}:full"
            return await built.connector.changes(source, Checkpoint(value))

    ordinary = await page(0)
    assert [c.external_id for c in ordinary.changes] == [file_id(b"b.md")]
    assert ordinary.next_checkpoint.value == f"v3:git:{REPO}:{old}:{new}:1"
    later = await page(1)  # not asked again: ``<n>`` counts the full list's entries
    assert [c.external_id for c in later.changes] == [file_id(b"b.md")]
    assert later.next_checkpoint.value == f"v3:git:{REPO}:{old}:{new}:2:full"


@pytest.mark.usefixtures("git")
@pytest.mark.parametrize("error", [KnownItemsUnavailable(), RuntimeError("synthetic")])
@pytest.mark.parametrize("number", [1, 2])
async def test_either_lookup_raising_gives_no_batch(
    tmp_path: Path, error: Exception, number: int
) -> None:
    await repository(tmp_path / f"{REPO}.git", [{b"a.md": b"a\n"}])
    built = rig(tmp_path)
    view = FailsAt(number, error)
    source, checkpoint = await returned(built, view)
    assert checkpoint.value.endswith(":0:full")
    with pytest.raises(type(error)):
        await built.connector.changes(source, checkpoint)
    assert len(view.lookups) == number


@pytest.mark.usefixtures("git")
async def test_a_thread_batch_needs_the_view(tmp_path: Path) -> None:
    await repository(tmp_path / f"{REPO}.git", [{b"a.md": b"a\n"}])
    built = with_threads(tmp_path)
    source = viewed(built.source, Counting(KnownItemsUnavailable()))
    with pytest.raises(KnownItemsUnavailable):
        await built.connector.changes(source, Checkpoint(f"v3:thread:{REPO}:0"))


@pytest.mark.usefixtures("git")
@pytest.mark.parametrize("count", [0, 1])
async def test_commits_the_mirror_lost_sync_again(tmp_path: Path, count: int) -> None:
    (head,) = await repository(tmp_path / f"{REPO}.git", [{b"a.md": b"a\n"}])
    built = rig(tmp_path)
    source, _ = await returned(built, Counting())
    lost = Checkpoint(f"v3:git:{REPO}:{SHA}:{head}:{count}:full")
    batch = await built.connector.changes(source, lost)
    assert not batch.changes
    assert not batch.complete
    assert batch.next_checkpoint.value == f"v3:git:{REPO}:{head}:{head}:0:full"
    listed = await built.connector.changes(source, batch.next_checkpoint)
    assert [c.external_id for c in listed.changes] == [
        file_id(b"a.md"),
        paths.commit_id(REPO, head),
    ]
