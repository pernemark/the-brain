"""The citation of one result (M10-2 criterion 2), and where the link of an older revision leads
(M10-18 criteria 3 to 5). Pure; synthetic values."""

from __future__ import annotations

import itertools
import random
import re
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import pytest

from brain.api import cited_calc, envelope
from brain.api.citation_policy import InvalidCitation, captured_text, cite
from brain.api.run_identity import RunContext
from brain.core.principals import Subject, parse_principal
from brain.extraction.anchors import LineAnchor, PageAnchor, SectionAnchor, SheetAnchor, SlideAnchor
from brain.permissions.revision_facts import RevisionFacts
from brain.permissions.scope_policy import EffectiveScope
from brain.permissions.views import VisibleAsset

REV = UUID("00000000-0000-4000-8000-000000000001")
WHEN = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
REV_LINK = "https://example.test/doc/rev-7"
ASSET_LINK = "https://example.test/doc"


def uuid(n: int) -> UUID:
    return UUID(int=n, version=4)


def make(**changes: Any) -> Any:
    args: dict[str, Any] = {
        "revision_link": REV_LINK,
        "asset_link": ASSET_LINK,
        "source_revision": "v7",
        "revision_id": REV,
        "captured_at": WHEN,
        "anchor": None,
        "current": False,
    }
    args.update(changes)
    return cite(**args)


def test_an_older_revision_links_to_where_the_item_is_now() -> None:
    full = make()
    assert full.link == ASSET_LINK
    assert make(revision_link=None).link == ASSET_LINK
    assert make(asset_link=None) is None
    assert (full.revision, full.revision_id, full.captured_at, full.anchor) == (
        "v7",
        REV,
        WHEN,
        None,
    )


@pytest.mark.parametrize(
    "link",
    [
        "/relative",
        "file:///etc/hosts",
        "javascript:alert(1)",
        "https://user:pw@example.test/x",
        "https://example.test/a b",
        "https://example.test/a\x00b",
        "https://example.test:0443/x",
        "https://example.test/" + "a" * 2048,
        "",
        7,
    ],
)
def test_uncitable_links(link: object) -> None:
    assert make(revision_link=link, asset_link=link) is None
    assert make(revision_link=None, asset_link=None) is None


BAD = "javascript:x"
WAS, NOW = "https://git.example.test/was-owner/was-name", "https://git.example.test/now-owner/now"
OTHER_HOST = "http://other.example.test:8443/was-owner/was-name"
THEN, LATER, THIRD = "a1" * 20, "b2" * 20, "c3" * 20
THEN_256, LATER_256 = "d4" * 32, "e5" * 32


def blob(repository: str, commit: str, path: str = "docs/a.md") -> str:
    return f"{repository}/blob/{commit}/{path}"


def commit(repository: str, of: str) -> str:
    return f"{repository}/commit/{of}"


HERE = blob(NOW, LATER)

# current, captured link, asset link, the link cited (``None``: not citable). M10-12 criterion 2,
# with M10-18 decisions 1, 3 and 4 for a revision that is not the current one.
CHOICES = [
    (True, REV_LINK, ASSET_LINK, ASSET_LINK),
    (True, REV_LINK, None, REV_LINK),
    (True, REV_LINK, BAD, None),
    (True, None, ASSET_LINK, ASSET_LINK),
    (True, None, None, None),
    (True, None, BAD, None),
    (True, BAD, ASSET_LINK, ASSET_LINK),
    (True, BAD, None, None),
    (True, BAD, BAD, None),
    (False, REV_LINK, ASSET_LINK, ASSET_LINK),
    (False, REV_LINK, None, None),
    (False, REV_LINK, BAD, None),
    (False, None, ASSET_LINK, ASSET_LINK),
    (False, None, None, None),
    (False, None, BAD, None),
    (False, BAD, ASSET_LINK, ASSET_LINK),
    (False, BAD, None, None),
    (False, BAD, BAD, None),
    # both of the form of a Git host: the asset's link at the commit of the captured one
    (False, blob(WAS, THEN), HERE, blob(NOW, THEN)),
    (False, blob(WAS, THEN, "old/b.md"), HERE, blob(NOW, THEN)),
    (False, blob(OTHER_HOST, THEN), HERE, blob(NOW, THEN)),
    (False, blob(WAS, THEN), blob(OTHER_HOST, LATER), blob(OTHER_HOST, THEN)),
    (False, commit(WAS, THEN), commit(NOW, LATER), commit(NOW, THEN)),
    (False, blob(WAS, THEN_256), blob(NOW, LATER_256), blob(NOW, THEN_256)),
    (False, commit(WAS, THEN_256), commit(NOW, LATER_256), commit(NOW, THEN_256)),
    (False, blob(WAS, THEN), blob(NOW, LATER_256), blob(NOW, THEN)),
    (False, blob(WAS, THEN_256), HERE, blob(NOW, THEN_256)),
    (True, blob(WAS, THEN), HERE, HERE),
    (True, blob(WAS, THEN), None, blob(WAS, THEN)),
    (False, blob(WAS, THEN), None, None),
    # a second commit id, in a path, stays as it is now
    (
        False,
        blob(WAS, THEN, f"x/{THIRD}/a.md"),
        blob(NOW, LATER, f"x/{LATER}/a.md"),
        blob(NOW, THEN, f"x/{LATER}/a.md"),
    ),
    (
        False,
        blob(WAS, THEN),
        blob(NOW, LATER, f"blob/{THIRD}/a"),
        blob(NOW, THEN, f"blob/{THIRD}/a"),
    ),
    # only one of them has the form, or each has the other one
    (False, blob(WAS, THEN), ASSET_LINK, ASSET_LINK),
    (False, REV_LINK, HERE, HERE),
    (False, None, HERE, HERE),
    (False, BAD, HERE, HERE),
    (False, blob(WAS, THEN), BAD, None),
    (False, blob(WAS, THEN), commit(NOW, LATER), commit(NOW, LATER)),
    (False, commit(WAS, THEN), HERE, HERE),
    # not a full commit id in lower case
    (False, blob(WAS, "a" * 39), HERE, HERE),
    (False, blob(WAS, "a" * 41), HERE, HERE),
    (False, blob(WAS, "a" * 63), HERE, HERE),
    (False, blob(WAS, "a" * 65), HERE, HERE),
    (False, blob(WAS, THEN.upper()), HERE, HERE),
    (False, blob(WAS, "main"), HERE, HERE),
    (False, commit(WAS, "a" * 39), commit(NOW, LATER), commit(NOW, LATER)),
    (False, commit(WAS, "a" * 41), commit(NOW, LATER), commit(NOW, LATER)),
    *(
        (False, blob(WAS, THEN), blob(NOW, no), blob(NOW, no))
        for no in ("b" * 39, "b" * 41, LATER.upper(), "main")
    ),
    # the id at another place of the address
    (False, blob(f"{WAS}/more", THEN), HERE, HERE),
    (False, blob("https://git.example.test/was-owner", THEN), HERE, HERE),
    (False, f"{WAS}/tree/{THEN}/docs/a.md", HERE, HERE),
    (False, f"{WAS}/blob/main/{THEN}/a.md", HERE, HERE),
    (False, f"{WAS}/blob/{THEN}", HERE, HERE),
    (False, f"{WAS}/blob/{THEN}/", HERE, HERE),
    (False, f"{WAS}/commit/{THEN}/docs", commit(NOW, LATER), commit(NOW, LATER)),
    (False, f"{WAS}/?at=/blob/{THEN}/a.md", HERE, HERE),
    (False, blob(WAS, THEN) + "?plain=1", HERE, HERE),
    (False, blob(WAS, THEN) + "#L1", HERE, HERE),
    (False, blob(WAS, THEN).replace("https:", "ftp:"), HERE, HERE),
    (False, blob(WAS, THEN), blob(f"{NOW}/more", LATER), blob(f"{NOW}/more", LATER)),
    (False, blob(WAS, THEN), HERE + "?plain=1", HERE + "?plain=1"),
    # what comes out has to pass the check itself
    (False, blob(WAS, THEN), blob("https://user:pw@git.example.test/now-owner/now", LATER), None),
    (False, blob(WAS, THEN), blob(NOW, LATER, "a b"), None),
    (False, blob(WAS, THEN_256), blob(NOW, LATER, "x" * (2048 - len(blob(NOW, LATER, "")))), None),
]


@pytest.mark.parametrize(("current", "captured", "asset", "cited"), CHOICES)
def test_the_choice_of_the_link(
    current: bool, captured: str | None, asset: str | None, cited: str | None
) -> None:
    made = make(current=current, revision_link=captured, asset_link=asset)
    assert (None if made is None else made.link) == cited


HEX = [THEN, LATER, THIRD, THEN_256, LATER_256]
WORDS = ["blob", "commit", "tree", "a", "b.md", "%20", "", ".", "..", "a" * 39, "a" * 41]
WORDS += [THEN.upper(), "x?y=1", "x#y", *HEX]


def some_link(rng: random.Random, name: str) -> str | None:
    """An address, mostly one of a Git host or nearly one. ``name`` is in its own words."""
    kind = rng.randrange(10)
    if kind == 0:
        return rng.choice([None, REV_LINK, ASSET_LINK, BAD, HERE, "https://example.test"])
    words = [rng.choice(WORDS) for _ in range(rng.randrange(1, 6))]
    own = [f"{name}-{word}" if rng.randrange(3) else word for word in words]
    host = f"https://{name}{rng.randrange(2)}.test"
    if kind < 3:
        return "/".join([host, *own])
    of = rng.choice(HEX if rng.randrange(5) else WORDS)
    form, more = ("commit", []) if rng.randrange(2) else ("blob", own)
    return "/".join([host, f"{name}-owner", f"{name}-name", form, of, *more])


def test_nothing_of_the_captured_link_but_a_commit_id() -> None:
    """M10-18 criterion 4: each segment is the one of the asset's link, or a whole commit id."""
    rng = random.Random(1018)
    whole, taken = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}"), 0
    for _ in range(20_000):
        captured, asset = some_link(rng, "then"), some_link(rng, "now")
        made = make(revision_link=captured, asset_link=asset)
        if made is None:
            continue
        assert asset is not None
        for one, own in itertools.zip_longest(made.link.split("/"), asset.split("/")):
            assert one == own or (one and whole.fullmatch(one)), (captured, asset)
        taken += made.link != asset
    assert taken > 2_000  # else the links were seldom of the form


@pytest.mark.parametrize(("current", "captured", "asset", "cited"), CHOICES)
def test_citable_and_the_envelope_agree(
    current: bool, captured: str | None, asset: str | None, cited: str | None
) -> None:
    """M10-12 criterion 4, M10-18 criterion 5."""
    seen = VisibleAsset(uuid(2), uuid(3), None, "docs/a.md", None, asset, REV)
    revision = REV if current else uuid(4)
    facts = RevisionFacts(seen, revision, "v7", WHEN, captured, False)
    context = RunContext(
        Subject("user", "synthetic", [parse_principal("fake:team/a")]),
        EffectiveScope(frozenset({uuid(3)}), frozenset(), False),
        (),
    )
    built = envelope.build(context, [cited_calc.item(facts)]).results
    assert [result.citation.link for result in built] == ([] if cited is None else [cited])
    assert cited_calc.citable(facts) is (cited is not None)


@pytest.mark.parametrize(
    ("anchor", "text"),
    [
        (PageAnchor(3, 4), "page=3-4"),
        (SlideAnchor(7, True), "slide=7/notes"),
        (SectionAnchor((2, 1, 3)), "section=2.1.3"),
        (LineAnchor(10, 24), "lines=10-24"),
        (SheetAnchor("S1", 1, 1, 20, 4), "sheet=S1!A1:D20"),
        (None, None),
    ],
)
def test_anchor_text(anchor: object, text: str | None) -> None:
    assert make(anchor=anchor).anchor == text


def test_time_is_cited_in_utc() -> None:
    local = datetime(2026, 1, 2, 5, 4, 5, tzinfo=timezone(timedelta(hours=2)))
    assert make(captured_at=local).captured_at == WHEN
    assert captured_text(local) == "2026-01-02T03:04:05.000000Z"
    assert captured_text(WHEN.replace(microsecond=120)) == "2026-01-02T03:04:05.000120Z"


class When(datetime):
    pass


class Str(str):
    pass


@pytest.mark.parametrize(
    "bad",
    [
        {"captured_at": datetime(2026, 1, 2)},
        {"captured_at": When(2026, 1, 2, tzinfo=UTC)},
        {"captured_at": "2026-01-02T00:00:00Z"},
        {"source_revision": ""},
        {"source_revision": "  "},
        {"source_revision": "v\x07"},
        {"source_revision": "v" * 1025},
        {"source_revision": Str("v1")},
        {"source_revision": 7},
        {"revision_id": str(REV)},
        {"anchor": "page=3"},
    ],
)
def test_invalid_inputs(bad: dict[str, Any]) -> None:
    with pytest.raises(InvalidCitation, match=r"^[a-z ]+$"):
        make(**bad)
