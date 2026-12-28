"""M05-25 criteria 3, 4 and 5: the revision of a thread states its text. Synthetic data only.

A listing and the thread's own record give one revision, whatever GitHub leaves out or orders
differently, and one value that the text has makes another. The API is replayed.
"""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any

import pytest

from brain.connectors.github import thread_listings
from brain.connectors.github.inventory import Repository
from brain.connectors.github.sync_config_policy import parse_settings
from brain.connectors.github.thread_policy import Kind, ThreadId
from brain.connectors.github.thread_view_policy import text_digest, view
from tests.connectors.github.sync_support import config, run
from tests.connectors.github.thread_support import (
    ALPHA,
    api_repo,
    comment,
    discover_exchanges,
    fetch,
    fetch_exchanges,
    issue,
    no_git,
    pull,
    repo,
    revision,
    thread_stub,
)

FULL = "synthetic-org/alpha"
LIMIT = 4000
LONG = "x" * 3000  # with the comments the text is over the limit
COMMENTS = ("c" * 600, "d" * 600)
KINDS: tuple[Kind, ...] = ("issue", "pull")


def labels(*names: Any) -> dict[str, Any]:
    return {"labels": [{"name": name} for name in names]}


# what the listing entry has, and what the record has
AGREE: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "labels in another order": (labels("b", "a", "\u00e9"), labels("\u00e9", "a", "b")),
    "two labels of one name": (labels("a", "b", "a"), labels("a", "a", "b")),
    "no label": (labels(), labels()),
    "no field of labels": ({"labels": None}, labels()),
    "a label that is no string": (labels(7, "b", "a"), labels("a", None, "b")),
    "labels of which one is no object": ({"labels": ["plain", {"name": "a"}]}, labels("a")),
    "no user": ({"user": None}, {"user": None}),
    "body null": ({"body": None}, {"body": None}),
    "body empty": ({"body": ""}, {"body": ""}),
    "body over the size limit": ({"body": LONG}, {"body": LONG}),
    **{
        f"line break {end!a}": ({"body": f"a{end}b", "title": f"a{end}b"},) * 2
        for end in ("\r\n", "\r", "\n", "\x85", "\u2028", "\u2029")
    },
    "draft no bool": ({"draft": "true"}, {"draft": "true"}),
    "nul and a lone surrogate": ({"body": "a\x00b\ud800"},) * 2,
}


def record_of(kind: Kind, **values: Any) -> dict[str, Any]:
    return issue(5, **values) if kind == "issue" else pull(5, **values)


@pytest.mark.anyio
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(("entry", "record"), AGREE.values(), ids=AGREE.keys())
async def test_the_listing_and_the_record_agree(
    kind: Kind, entry: dict[str, Any], record: dict[str, Any]
) -> None:
    listing: tuple[list[Any], list[Any]] = ([record_of(kind, **entry)], [])
    listed = run(
        discover_exchanges([repo(ALPHA)], {ALPHA: listing if kind == "issue" else listing[::-1]})
    )
    found = {
        item.ref.external_id: item.ref.source_revision
        for item in (await listed.connector.discover(listed.source)).items
    }
    comments = [
        comment(f"{api_repo()}/issues/5", n, text) for n, text in enumerate(COMMENTS, start=1)
    ]
    own = record_of(kind, **record) | {"comments": 2}
    read = run(fetch_exchanges(kind, 5, own, comments), max_item_bytes=LIMIT)
    item = await fetch(read.connector, read.source, kind, 5)
    assert item.source_revision == found[f"repo/{ALPHA}/{kind}/5"]
    assert len(item.content) <= LIMIT
    assert (len(item.content) == LIMIT) == (record.get("body") == LONG)


ONE_VALUE: dict[str, dict[str, Any]] = {
    "author": {"user": {"login": "synthetic-user-9", "id": 1}},
    "no author": {"user": None},
    "a label": labels("synthetic-other"),
    "one label more": labels("synthetic-label", "synthetic-other"),
    "no label": labels(),
    "body": {"body": "Another body"},
    "no body": {"body": None},
    "body beyond the size limit": {"body": LONG + "y"},
}


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("changed", ONE_VALUE.values(), ids=ONE_VALUE.keys())
def test_one_value_of_the_text_alone(kind: Kind, changed: dict[str, Any]) -> None:
    """The fields of before M05-25 are in ``test_revision_sensitive``."""
    base = record_of(kind, body=LONG, **labels("synthetic-label"))
    assert revision(kind, base) != revision(kind, base | changed)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("full", ["synthetic-org-2/alpha", "synthetic-org/omega"])
def test_the_login_and_the_name_of_the_repository(kind: Kind, full: str) -> None:
    base = record_of(kind)
    assert revision(kind, base) != revision(kind, base, full)


@pytest.mark.parametrize("kind", KINDS)
def test_the_digest_is_of_the_text_of_the_view(kind: Kind) -> None:
    record = record_of(kind, body=LONG, **labels("b", "a"))
    thread = ThreadId(kind, ALPHA, 5)
    text = view(thread, record, FULL, [], 1 << 20)
    assert text_digest(thread, record, FULL) == hashlib.sha256(text).hexdigest()
    assert b"\nLabels: a, b\n" in text


@pytest.mark.anyio
async def test_the_loop_gets_a_turn_between_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """No more than one page of texts is worked out in one turn, and no listing keeps a text."""
    turns, taken = 0, dict[int, int]()

    def counted(thread: ThreadId, record: dict[str, object], full: str) -> str:
        taken[turns] = taken.get(turns, 0) + 1
        return text_digest(thread, record, full)

    async def others() -> None:
        nonlocal turns
        while True:
            turns += 1
            await asyncio.sleep(0)

    monkeypatch.setattr(thread_listings, "text_digest", counted)
    entries = [issue(n) for n in range(1, 251)], [pull(n) for n in range(251, 401)]
    stub = thread_stub([no_git(repo(ALPHA))], {ALPHA: entries})
    beside = asyncio.create_task(others())
    try:
        listed = await thread_listings.repository_threads(
            stub, parse_settings(config()), Repository(ALPHA, no_git(repo(ALPHA)))
        )
    finally:
        beside.cancel()
    assert len(listed) == 400
    assert list(taken.values()) == [100, 100, 50, 100, 50]
