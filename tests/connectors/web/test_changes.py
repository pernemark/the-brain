"""Criterion 5 of M04-4: ``WebConnector.changes`` and ``checkpoint_policy``.

Every host is under ``.test`` and every page is synthetic. The site changes between passes by
editing the replay transport's page map.
"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from brain.connectors.web import identity_policy
from brain.connectors.web.budget_calc import BATCH_BYTES
from brain.connectors.web.checkpoint_policy import (
    WebCheckpointError,
    checkpoint_of,
    parse_checkpoint,
)
from brain.connectors.web.url_policy import WebUrl, normalise
from brain.core import connector_api

from .crawl_support import SITE, Page, Web, drain, html, status, text, web

pytestmark = pytest.mark.anyio

PAGES = 12


def site_pages() -> dict[str, Page]:
    links = [f"/p{n}" for n in range(PAGES)]
    pages = {f"{SITE}/": html(*links, title="Home")}
    for n in range(PAGES):
        pages[f"{SITE}/p{n}"] = html(title=f"Page {n}")
    return pages


def site(**config: object) -> Web:
    return web(site_pages(), dict(config))


def url(text_: str) -> WebUrl:
    parsed = normalise(text_)
    assert isinstance(parsed, WebUrl)
    return parsed


def flat(batches: list[connector_api.ChangeBatch]) -> list[connector_api.Change]:
    return [change for batch in batches for change in batch.changes]


def by_id(changes: list[connector_api.Change]) -> dict[str, connector_api.Change]:
    return {change.external_id: change for change in changes}


def shape(changes: Sequence[connector_api.Change]) -> list[tuple[str, str, str | None, str]]:
    return [(c.kind, c.external_id, c.source_revision, c.change_key) for c in changes]


async def test_a_first_pass_reports_every_item_added() -> None:
    w = site()
    batches, checkpoint = await drain(w.connector(), w.source)
    changes = flat(batches)
    assert len(changes) == PAGES + 1
    assert checkpoint == connector_api.Checkpoint("web1:2:0")
    assert batches[-1].complete is True
    assert all(batch.complete is False for batch in batches[:-1])
    home = by_id(changes)[f"{SITE}/"]
    page = by_id(changes)[f"{SITE}/p3"]
    for change, title in ((home, "Home"), (page, "Page 3")):
        assert change.kind == "added"
        assert change.title == title
        assert change.collection_id == SITE
        assert change.path == identity_policy.item_path(url(change.external_id))
        assert change.source_revision == identity_policy.revision_of(
            w.transport.pages[change.external_id].body
        )
        assert change.change_key == identity_policy.change_key(
            "added", change.external_id, change.source_revision or "", 1
        )


async def test_an_unchanged_second_pass_has_new_keys_and_the_same_revisions() -> None:
    w = site()
    connector = w.connector()
    first, checkpoint = await drain(connector, w.source)
    second, after = await drain(connector, w.source, checkpoint.value)
    assert after == connector_api.Checkpoint("web1:3:0")
    one, two = flat(first), flat(second)
    assert [(c.external_id, c.source_revision) for c in one] == [
        (c.external_id, c.source_revision) for c in two
    ]
    assert not {c.change_key for c in one} & {c.change_key for c in two}


async def test_a_page_changed_a_b_a_gives_three_keys() -> None:
    w = site()
    connector = w.connector()
    target = f"{SITE}/p1"
    keys, revisions = [], []
    checkpoint = None
    for body in ("A", "B", "A"):
        w.transport.pages[target] = html(title=body)
        batches, next_checkpoint = await drain(
            connector, w.source, None if checkpoint is None else checkpoint.value
        )
        checkpoint = next_checkpoint
        change = by_id(flat(batches))[target]
        keys.append(change.change_key)
        revisions.append(change.source_revision)
    assert len(set(keys)) == 3
    assert revisions[0] == revisions[2] != revisions[1]


async def test_a_page_deleted_then_returning_and_deleted_twice() -> None:
    w = site()
    connector = w.connector()
    target = f"{SITE}/p2"
    original = w.transport.pages[target]
    kinds, keys = [], []
    checkpoint: connector_api.Checkpoint | None = None
    for page in (original, status(404), original, status(410), status(404)):
        w.transport.pages[target] = page
        batches, after = await drain(
            connector, w.source, None if checkpoint is None else checkpoint.value
        )
        checkpoint = after
        change = by_id(flat(batches))[target]
        kinds.append(change.kind)
        keys.append(change.change_key)
        if change.kind == "deleted":
            assert change.path is None
            assert change.source_revision is None
            assert change.collection_id is None
    assert kinds == ["added", "deleted", "added", "deleted", "deleted"]
    assert len(set(keys)) == 5


@pytest.mark.parametrize("batch_pages", [1, 2, 50])
async def test_splits_give_the_same_changes(batch_pages: int) -> None:
    whole = site(batch_pages=1000)
    reference = shape(flat((await drain(whole.connector(), whole.source))[0]))
    w = site(batch_pages=batch_pages)
    batches, _ = await drain(w.connector(), w.source)
    assert shape(flat(batches)) == reference
    assert all(len(batch.changes) <= batch_pages for batch in batches)
    expected_batches = -(-(PAGES + 1) // batch_pages) + (1 if (PAGES + 1) % batch_pages == 0 else 0)
    assert len(batches) == expected_batches


async def test_a_batch_is_cut_by_pages_not_by_time() -> None:
    # ten seconds between requests on the fake clock: a batch still holds batch_pages pages
    w = site(batch_pages=4, min_delay_seconds=10)
    connector = w.connector()
    started = w.clock.clock()
    batch = await connector.changes(w.source, None)
    assert len(batch.changes) == 4
    assert batch.complete is False
    assert w.clock.clock() - started >= 30


async def test_each_mid_pass_checkpoint_replays_on_a_fresh_instance() -> None:
    w = site(batch_pages=2)
    batches, _ = await drain(w.connector(), w.source)
    starts: list[str | None] = [None] + [b.next_checkpoint.value for b in batches[:-1]]
    for index, start in enumerate(starts):
        fresh = w.connector()
        checkpoint = None if start is None else connector_api.Checkpoint(start)
        replayed = await fresh.changes(w.source, checkpoint)
        assert shape(replayed.changes) == shape(batches[index].changes)
        assert replayed.next_checkpoint == batches[index].next_checkpoint
        assert replayed.complete is batches[index].complete


async def test_the_same_checkpoint_twice_on_one_instance() -> None:
    w = site(batch_pages=3)
    connector = w.connector()
    first = await connector.changes(w.source, None)
    second = await connector.changes(w.source, first.next_checkpoint)
    again = await connector.changes(w.source, first.next_checkpoint)
    assert shape(again.changes) == shape(second.changes)
    assert again.next_checkpoint == second.next_checkpoint


async def test_a_checkpoint_past_the_end_finishes_the_pass() -> None:
    w = site()
    batch = await w.connector().changes(w.source, connector_api.Checkpoint("web1:4:999"))
    assert batch.changes == ()
    assert batch.complete is True
    assert batch.next_checkpoint == connector_api.Checkpoint("web1:5:0")


@pytest.mark.parametrize(
    "value",
    [
        "web1:0:0",
        "web1:01:0",
        "web1:1:01",
        "web2:1:0",
        "web1:1",
        "web1:1:0:0",
        "web1:1234567890123:0",
        "web1:1:1234567890123",
        "web1:1:-1",
        "web1:-1:0",
        "web1:+1:0",
        "web1: 1:0",
        "web1:1:0 ",
        "web1:\u0661:0",
        "WEB1:1:0",
        "",
    ],
)
async def test_checkpoint_refusals(value: str) -> None:
    w = site()
    try:
        checkpoint = connector_api.Checkpoint(value)
    except connector_api.InvalidValue:
        return  # the contract refuses it before the connector sees it
    with pytest.raises(WebCheckpointError) as caught:
        await w.connector().changes(w.source, checkpoint)
    assert str(caught.value) == "the web checkpoint is invalid"
    assert isinstance(caught.value, connector_api.ConnectorError)
    assert value.strip() == "" or value not in str(caught.value)


def test_checkpoint_policy() -> None:
    assert parse_checkpoint(None) == (1, 0)
    assert parse_checkpoint(connector_api.Checkpoint("web1:7:42")) == (7, 42)
    assert parse_checkpoint(connector_api.Checkpoint("web1:999999999999:0")) == (999999999999, 0)
    assert checkpoint_of(1, 0) == connector_api.Checkpoint("web1:1:0")
    for bad in ((0, 0), (1, -1), (10**12, 0), (1, 10**12), (True, 0)):
        with pytest.raises(WebCheckpointError):
            checkpoint_of(*bad)


async def test_no_checkpoint_is_long_and_none_holds_a_url() -> None:
    w = site(batch_pages=1)
    batches, _ = await drain(w.connector(), w.source)
    for batch in batches:
        value = batch.next_checkpoint.value
        assert len(value) <= 40
        assert "site.test" not in value
        assert "/" not in value


async def test_an_incomplete_batch_without_changes_still_moves() -> None:
    pages = site_pages()
    for n in range(PAGES):
        pages[f"{SITE}/p{n}"] = status(500)
    w = web(pages, {"batch_pages": 2})
    batches, _ = await drain(w.connector(), w.source)
    empty = [batch for batch in batches if not batch.changes and not batch.complete]
    assert empty
    checkpoints = [batch.next_checkpoint.value for batch in batches]
    assert len(set(checkpoints)) == len(checkpoints)


async def test_held_bodies_within_batch_bytes() -> None:
    big = BATCH_BYTES // 3 + 1
    pages = {f"{SITE}/": html("/b1", "/b2", "/b3")}
    for n in (1, 2, 3):
        pages[f"{SITE}/b{n}"] = text(str(n) * big)
    w = web(pages, {"batch_pages": 10})
    connector = w.connector()
    batch = await connector.changes(w.source, None)
    assert len(batch.changes) == 4
    w.reset_requests()
    for change in batch.changes:
        ref = connector_api.ItemRef(change.external_id, change.path, change.source_revision)
        await connector.fetch(w.source, ref)
    assert w.asked() == [f"{SITE}/b3"]  # the third big body did not fit; nothing else is asked


@pytest.mark.parametrize("extra", [0, 1])
async def test_held_bodies_at_batch_bytes_and_one_byte_past(extra: int) -> None:
    home = html("/b1", "/b2")
    first = BATCH_BYTES // 2
    second = BATCH_BYTES - len(home.body) - first + extra
    pages = {f"{SITE}/": home, f"{SITE}/b1": text(b"1" * first), f"{SITE}/b2": text(b"2" * second)}
    w = web(pages, {"batch_pages": 10})
    connector = w.connector()
    batch = await connector.changes(w.source, None)
    assert len(batch.changes) == 3
    w.reset_requests()
    for change in batch.changes:
        ref = connector_api.ItemRef(change.external_id, change.path, change.source_revision)
        await connector.fetch(w.source, ref)
    assert w.asked() == ([] if extra == 0 else [f"{SITE}/b2"])


async def test_held_bodies_are_dropped_by_the_next_call() -> None:
    w = site(batch_pages=2)
    connector = w.connector()
    first = await connector.changes(w.source, None)
    await connector.changes(w.source, first.next_checkpoint)
    w.reset_requests()
    change = first.changes[0]
    ref = connector_api.ItemRef(change.external_id, change.path, change.source_revision)
    await connector.fetch(w.source, ref)
    assert w.asked() == [change.external_id]


async def test_another_source_starts_from_scratch() -> None:
    w = site(batch_pages=2)
    other = site(batch_pages=2)
    connector = w.connector()
    first = await connector.changes(w.source, None)
    replayed = await connector.changes(other.source, first.next_checkpoint)
    reference = await other.connector().changes(other.source, first.next_checkpoint)
    assert shape(replayed.changes) == shape(reference.changes)


async def test_too_large_is_added_under_the_marker() -> None:
    pages = {f"{SITE}/": html("/big"), f"{SITE}/big": text("x" * 5000)}
    w = web(pages, max_item_bytes=1000)
    batches, _ = await drain(w.connector(), w.source)
    change = by_id(flat(batches))[f"{SITE}/big"]
    assert change.kind == "added"
    assert change.source_revision == "too_large"
    assert change.title is None
