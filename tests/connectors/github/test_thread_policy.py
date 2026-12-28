"""M05-8 criterion 1: thread ids, paths, titles, links and revisions (decision 1).

Synthetic values only (``synthetic-org/alpha``, numbers and ids made up).
"""

from __future__ import annotations

from typing import Any

import pytest

from brain.connectors.github import item_ids_policy as item_ids
from brain.connectors.github import thread_policy as threads
from brain.connectors.github.thread_policy import ThreadId
from brain.core.connector_api import MAX_KEY_BYTES, MAX_TITLE_BYTES
from brain.core.text_policy import text_ok
from tests.connectors.github.thread_support import GHES_WEB, WEB, issue, pull, revision

LARGEST = 2**63 - 1
DIGEST = "0" * 64  # of a text that this test does not look at
TITLES = [
    "with\x00nul",
    "lone \ud800 surrogate",
    "x" * (MAX_TITLE_BYTES + 10),
    "\u00e9" * MAX_TITLE_BYTES,
    "line\r\nbreak\x85next\u2028and\u2029end",
]
REFUSED = [
    "repo/7/issue/07",
    "repo/7/issue/+7",
    "repo/7/issue/0",
    "repo/7/issue/\uff17",
    "repo/7/issue/7/",
    "repo/7/issues/7",
    "repo/7/pulls/7",
    "repo/7/pull/07",
    "repo/7/pull/0",
    f"repo/7/issue/{2**63}",
    "repo/07/issue/7",
    "repo/7",
    "repo/7/file/x",
]


@pytest.mark.parametrize("kind", ["issue", "pull"])
@pytest.mark.parametrize("number", [1, 7, LARGEST])
def test_external_id_round_trip(kind: Any, number: int) -> None:
    value = threads.external_id(kind, 7, number)
    assert value == f"repo/7/{kind}/{number}"
    parsed = threads.parse_external_id(value)
    assert parsed is not None
    assert (parsed.kind, parsed.repository_id, parsed.number) == (kind, 7, number)
    item = item_ids.parse(value)
    assert item is not None
    assert (item.form, item.repository_id, item.number) == (kind, 7, number)
    assert len(value.encode()) <= MAX_KEY_BYTES
    assert threads.change_key(parsed, "state:" + "0" * 64).startswith(value + ":state:")


@pytest.mark.parametrize("value", REFUSED)
def test_external_id_refused(value: str) -> None:
    assert threads.parse_external_id(value) is None
    item = item_ids.parse(value)
    assert item is None or item.form not in ("issue", "pull")


@pytest.mark.parametrize(
    ("web", "expected"),
    [
        (WEB, "https://github.com"),
        (GHES_WEB, "https://ghes.example.test"),
        (
            "https://ghes.example.test:8443",
            "https://ghes.example.test:8443",
        ),
    ],
)
def test_path_title_link(web: str, expected: str) -> None:
    full = "synthetic-org/alpha"
    found = threads.facts(full, web, ThreadId("issue", 101, 5), issue(5, title="Hello"), DIGEST)
    assert found.external_id == "repo/101/issue/5"
    assert found.collection_id == "repo/101"
    assert found.path == "synthetic-org/alpha/issues/5"
    assert found.label == "synthetic-org/alpha#5: Hello"
    assert found.link == f"{expected}/synthetic-org/alpha/issues/5"
    assert ":443" not in found.link
    pulled = threads.facts(full, web, ThreadId("pull", 101, 6), pull(6, title="Change"), DIGEST)
    assert pulled.path == "synthetic-org/alpha/pull/6"
    assert pulled.label == "synthetic-org/alpha#6: Change"
    assert pulled.link == f"{expected}/synthetic-org/alpha/pull/6"
    assert found.change_key == f"repo/101/issue/5:{found.revision}"


@pytest.mark.parametrize(
    "title", TITLES, ids=["nul", "surrogate", "long", "long-multibyte", "breaks"]
)
def test_title_cleaned(title: str) -> None:
    found = threads.title("synthetic-org/alpha", ThreadId("issue", 101, 5), issue(5, title=title))
    assert text_ok(found, MAX_TITLE_BYTES)
    assert found.startswith("synthetic-org/alpha#5: ")
    for broken in ("\x00", "\r", "\n", "\x85", "\u2028", "\u2029"):
        assert broken not in found


@pytest.mark.parametrize("title", [None, 7, ["x"], b"bytes"])
def test_title_not_str(title: Any) -> None:
    found = threads.title("synthetic-org/alpha", ThreadId("pull", 101, 5), pull(5, title=title))
    assert found == "synthetic-org/alpha#5"


def _listing_entry(value: dict[str, Any]) -> dict[str, Any]:
    """The same thread as a listing gives it: fewer fields than the object record."""
    keep = (*threads.PULL_FIELDS, "body", "user", "labels", "url", "repository_url", "issue_url")
    return {key: value[key] for key in keep if key in value}


@pytest.mark.parametrize("kind", ["issue", "pull"])
def test_revision_listing_equals_record(kind: Any) -> None:
    full_record = issue(5, closed_at="2026-05-03T10:00:00Z") if kind == "issue" else pull(5)
    full_record |= {"body": "a long body", "comments": 4, "milestone": None}
    entry = _listing_entry(full_record)
    assert revision(kind, entry) == revision(kind, full_record)
    assert revision(kind, full_record).startswith("state:")


# Written out (not taken from ``thread_policy``), so a field left out of the revision is caught.
LISTED = ("id", "number", "title", "state", "locked", "updated_at", "closed_at")
FIELDS: list[tuple[str, str, Any]] = [
    *(("issue", name, "changed") for name in LISTED),
    *(("pull", name, "changed") for name in (*LISTED, "draft", "merged_at")),
]


@pytest.mark.parametrize(("kind", "name", "value"), FIELDS)
def test_revision_sensitive(kind: Any, name: str, value: Any) -> None:
    """The fields alone: the text is one and the same (its own are in ``test_thread_revisions``)."""
    base = issue(5) if kind == "issue" else pull(5)
    assert threads.revision(kind, base, DIGEST) != threads.revision(
        kind, base | {name: value}, DIGEST
    )
    missing = {key: item for key, item in base.items() if key != name}
    if base.get(name) is not None:
        assert threads.revision(kind, base, DIGEST) != threads.revision(kind, missing, DIGEST)
    for unlisted in ("body", "comments", "labels", "user", "html_url"):
        assert threads.revision(kind, base, DIGEST) == threads.revision(
            kind, base | {unlisted: "other"}, DIGEST
        )


def test_ids_hide_numbers() -> None:
    thread = ThreadId("issue", 101, 5)
    assert "101" not in repr(thread)
    assert "5" not in repr(thread)
