"""How two states of what people decided differ, and the form of the file (``docs/work/M12-84.md``
decisions 1 and 2, criteria 1 and 2). Pure.

Mutations, each red: the order of the differences; an unreadable row on both sides passed over; the
digest not compared; ``==`` in place of the canonical JSON.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any
from uuid import UUID

import pytest

from brain.operations import decisions_file_calc as file_calc
from brain.operations.decisions_calc import (
    Approval,
    Decisions,
    SavedIdentity,
    SavedSource,
    compare,
)
from brain.operations.decisions_file_calc import NotSaved, TooLarge, parse, text_of, too_deep

ID, OTHER = UUID(int=1), UUID(int=2)
OLD, NEW = "0" * 64, "a" * 64


def source(**changed: Any) -> SavedSource:
    made = SavedSource(ID, "wiki", "web", "on", digest=NEW, settings={"page": 1})
    return replace(made, **changed)


def lines(was: Decisions, now: Decisions, there: Any = ()) -> list[tuple[Any, ...]]:
    return [tuple(each.row().values()) for each in compare(was, now, there)]


def of_sources(was: SavedSource, now: SavedSource) -> list[tuple[Any, ...]]:
    return lines(Decisions([was]), Decisions([now]))


# --- the comparison -------------------------------------------------------------------------------

SETTINGS = (None, "settings", "wiki")


@pytest.mark.parametrize(
    ("was", "now", "found"),
    [
        ({"a": 1}, {"a": 2}, [("a", "set", "set to another value")]),
        ({"a": 1}, {"a": True}, [("a", "set", "set to another value")]),
        ({"a": 1}, {"a": 1.0}, [("a", "set", "set to another value")]),
        ({"a": 1}, {}, [("a", "set", "not set")]),
        ({}, {"a": None}, [("a", "not set", "set")]),
        (
            {"scope": {"exclude": ["x", "y"], "same": 1}},
            {"scope": {"exclude": ["x"], "same": 1}},
            [("scope.exclude", "set", "set to another value")],
        ),
        ({"a": {"b": 1}}, {"a": 1}, [("a", "set", "set to another value")]),
        (
            {"password": None},
            {"password": None},
            [(None, "set", "another value that is not shown")],
        ),
    ],
)
def test_the_settings_give_the_name_of_the_key_and_no_value(
    was: dict[str, Any], now: dict[str, Any], found: list[tuple[Any, ...]]
) -> None:
    assert of_sources(source(settings=was, digest=OLD), source(settings=now)) == [
        (*SETTINGS, *each) for each in found
    ]


def test_the_same_settings_have_no_line_whatever_the_order_of_the_keys() -> None:
    assert of_sources(source(settings={"a": 1, "b": 2}), source(settings={"b": 2, "a": 1})) == []


@pytest.mark.parametrize(
    ("was", "now", "sides"),
    [
        (True, True, ("unreadable", "unreadable")),
        (True, False, ("unreadable", "readable")),
        (False, True, ("readable", "unreadable")),
    ],
)
def test_settings_that_nobody_can_compare_are_a_difference(
    was: bool, now: bool, sides: tuple[str, str]
) -> None:
    rows = [
        source(unreadable=True, digest=None, settings=None) if broken else source()
        for broken in (was, now)
    ]
    assert of_sources(*rows) == [(*SETTINGS, None, *sides)]


@pytest.mark.parametrize(
    ("was", "now", "more"),
    [
        (None, ("a",), True),
        (("a",), None, False),
        (("a",), ("a", "b"), True),
        (("a", "b"), ("a",), False),
        (("a", "b"), ("b", "c"), True),
    ],
)
def test_an_approval_gives_more_when_it_has_a_name_that_was_not_approved(
    was: tuple[str, ...] | None, now: tuple[str, ...] | None, more: bool
) -> None:
    sides = [
        source(approval=None if names is None else Approval(names, NEW)) for names in (was, now)
    ]
    shown = [None if n is None else f"{', '.join(n)} (digest {NEW})" for n in (was, now)]
    assert of_sources(*sides) == [("more" if more else None, "approval", "wiki", None, *shown)]


def test_an_approval_that_fits_the_settings_again_gives_more() -> None:
    """The row is the same on both sides: the settings had moved on, and went back with it."""
    held = Approval(("token",), OLD)
    was = source(approval=held)
    now = source(approval=held, digest=OLD, settings={"page": 0})
    assert of_sources(was, now) == [
        (
            *("more", "approval", "wiki", None),
            f"token (digest {OLD}, not for these settings)",
            f"token (digest {OLD})",
        ),
        (*SETTINGS, "page", "set", "set to another value"),
    ]
    assert of_sources(now, was)[0][0] is None


def test_an_approval_for_the_settings_that_a_person_puts_back_gives_more() -> None:
    """It was taken back, and the backup has it for the settings of the file beside other ones."""
    now = source(approval=Approval(("token",), NEW), digest=OLD, settings={"page": 0})
    is_ = f"token (digest {NEW}, not for these settings)"
    assert of_sources(source(), now)[0] == ("more", "approval", "wiki", None, None, is_)
    had = source(approval=Approval(("token",), NEW))
    assert of_sources(had, now)[0][0] is None  # it was approved then
    fits = replace(now, approval=Approval(("token",), OLD))
    assert of_sources(had, fits)[0][0] == "more"  # the same names, but for older settings
    third = replace(now, approval=Approval(("token",), "b" * 64))
    assert of_sources(source(), third)[0][0] is None  # for neither of the two
    stale = source(approval=Approval(("token",), OLD))  # approved then, but for other settings
    assert of_sources(stale, now)[0] == (
        *("more", "approval", "wiki", None),
        f"token (digest {OLD}, not for these settings)",
        is_,
    )


def test_a_source_that_was_removed_is_only_removed_again() -> None:
    was = source(state="removed", digest=None, settings=None)
    now = source(state="off", approval=Approval(("a",), NEW), schedule="0 1 * * *")
    assert of_sources(was, now) == [("more", "source", "wiki", None, "removed", "off")]
    assert lines(Decisions([was]), Decisions()) == [
        (None, "source", "wiki", None, "removed", "absent")
    ]
    broken = replace(now, unreadable=True, digest=None, settings=None, approval=None)
    assert [line[1] for line in of_sources(was, broken)] == ["source"]
    assert [line[1] for line in of_sources(broken, was)] == ["source"]
    retired = Decisions([was], frozenset({(ID, "c")}))
    assert lines(retired, Decisions([now]), {(ID, "c")}) == lines(retired, Decisions([now]))
    assert [row[1] for row in lines(retired, Decisions([now]), {(ID, "c")})] == ["source"]


def test_a_source_that_one_side_does_not_have() -> None:
    there = source(approval=Approval(("a",), NEW))
    assert lines(Decisions([there]), Decisions()) == [
        (None, "source", "wiki", None, "on", "absent")
    ]
    assert lines(Decisions(), Decisions([there])) == [
        ("more", "source", "wiki", None, "absent", "on")
    ]


def test_what_gives_more_access_comes_first() -> None:
    """Criterion 8: the order. By name each of the second group would come before."""
    z_on, a_off = source(name="z"), source(id=OTHER, name="a", state="off", schedule="1")
    was = Decisions(
        [replace(z_on, state="off"), replace(a_off, state="on", schedule="2")],
        frozenset({(ID, "gone"), (ID, "late")}),
        [
            SavedIdentity("lost", True),
            SavedIdentity("off", False),
            SavedIdentity("reader", True, frozenset({"web:g/kept", "web:g/lost"}), frozenset({ID})),
        ],
    )
    now = Decisions(
        [z_on, a_off],
        frozenset({(OTHER, "retired")}),
        [
            SavedIdentity("new", True),
            SavedIdentity("off", True),
            SavedIdentity(
                *("reader", False, frozenset({"web:g/kept", "web:g/more"}), frozenset({OTHER}))
            ),
        ],
    )
    assert lines(was, now, {(ID, "gone"), (OTHER, "retired")}) == [
        ("more", "source", "z", None, "off", "on"),
        ("more", "collection", "z", "gone", "retired", "not retired"),
        ("more", "collection", "z", "late", "retired", "not there yet"),
        ("more", "identity", "new", None, "absent", "on"),
        ("more", "identity", "off", None, "off", "on"),
        ("more", "identity principal", "reader", None, None, "web:g/more"),
        ("more", "identity source", "reader", None, None, "a"),
        (None, "source", "a", None, "on", "off"),
        (None, "collection", "a", "retired", "not retired", "retired"),
        (None, "identity", "lost", None, "on", "absent"),
        (None, "identity", "reader", None, "on", "off"),
        (None, "identity principal", "reader", None, "web:g/lost", None),
        (None, "identity source", "reader", None, "z", None),
        (None, "settings", "a", "schedule", "2", "1"),
    ]


# --- the file -------------------------------------------------------------------------------------

FULL = Decisions(
    [
        source(approval=Approval(("b", "a"), OLD), settings={"z": 1, "a": {"k": [None, "é\x7f"]}}),
        source(id=OTHER, name="broken", unreadable=True, digest=None, settings=None),
        source(id=UUID(int=3), name="gone", state="removed", digest=None, settings=None),
    ],
    frozenset({(ID, "A"), (OTHER, "A")}),
    [SavedIdentity("reader", False, frozenset({"web:g/a"}), frozenset({ID, OTHER}))],
)


def payload() -> dict[str, Any]:
    found = json.loads(text_of(FULL))
    assert isinstance(found, dict)
    return found


def test_the_file_gives_back_what_was_saved_and_is_sorted_ascii() -> None:
    text = text_of(FULL)
    assert lines(FULL, parse(text.encode()), {(ID, "A")}) == [
        (None, "settings", "broken", None, "unreadable", "unreadable")
    ]
    assert text.isascii()
    assert "\x7f" not in text
    first = replace(FULL.sources[0], approval=Approval(("a", "b"), OLD))
    turned = Decisions([*FULL.sources[:0:-1], first], FULL.retired, FULL.identities)
    assert text_of(turned) == text


def changed(*path: Any, to: Any) -> bytes:
    found: Any = payload()
    inner = found
    for step in path[:-1]:
        inner = inner[step]
    inner[path[-1]] = to
    return json.dumps(found).encode()


def without(*path: Any) -> bytes:
    found: Any = payload()
    inner = found
    for step in path[:-1]:
        inner = inner[step]
    del inner[path[-1]]
    return json.dumps(found).encode()


SOURCES, IDENTITIES, RETIRED = "sources", "service_identities", "retired_collections"
NESTED: Any = 1
for _ in range(file_calc.MAX_DEPTH + 1):
    NESTED = [NESTED]


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\xff\xfe",
        b"null",
        b"[]",
        b"{}",
        b'{"version": 1}',
        b"[" * 1_000_000,
        b'{"a":' * 1_000_000,
        b"9" * 5000,
        text_of(FULL).encode()[:-1],
        text_of(FULL).encode() + b"{}",
        text_of(FULL).encode().replace(b'"version": 1', b'"version": 1, "version": 1'),
        text_of(FULL).encode().replace(b'"z": 1', b'"z": NaN'),
        text_of(FULL).encode().replace(b'"z": 1', b'"z": 1e999'),
        changed("version", to=2),
        changed("version", to=True),
        changed("more", to=1),
        without(IDENTITIES),
        changed(SOURCES, to={}),
        changed(SOURCES, 0, to=[]),
        without(SOURCES, 0, "state"),
        changed(SOURCES, 0, "extra", to=1),
        changed(SOURCES, 0, "id", to="1"),
        changed(SOURCES, 0, "id", to=f"{{{OTHER}}}"),
        changed(SOURCES, 0, "id", to=str(UUID(int=3))),
        changed(SOURCES, 0, "name", to="wiki"),
        changed(SOURCES, 0, "name", to=1),
        changed(SOURCES, 0, "name", to=""),
        changed(SOURCES, 0, "state", to="draft"),
        changed(SOURCES, 0, "unreadable", to=False),
        changed(SOURCES, 0, "unreadable", to=1),
        changed(SOURCES, 2, "unreadable", to=True),
        changed(SOURCES, 2, "settings", to=[1]),
        changed(SOURCES, 2, "settings", to=None),
        changed(SOURCES, 2, "settings", "deep", to=NESTED),
        changed(SOURCES, 2, "digest", to="A" * 64),
        changed(SOURCES, 2, "digest", to=NEW + "\n"),
        changed(SOURCES, 2, "schedule", to=5),
        changed(SOURCES, 2, "approval", to={"names": [], "digest": NEW}),
        changed(SOURCES, 2, "approval", "names", to=["a", "a"]),
        changed(SOURCES, 2, "approval", "digest", to=None),
        changed(RETIRED, 0, "source_id", to=str(UUID(int=9))),
        changed(RETIRED, 0, to=payload()[RETIRED][1]),
        changed(IDENTITIES, 0, "state", to="removed"),
        changed(IDENTITIES, 0, "principals", to=["a", "a"]),
        changed(IDENTITIES, 0, "sources", to=[str(UUID(int=9))]),
        changed(IDENTITIES, to=payload()[IDENTITIES] * 2),
    ],
)
def test_what_is_no_such_file_is_refused_without_a_word_of_it(data: bytes) -> None:
    with pytest.raises(NotSaved) as caught:
        parse(data)
    assert str(caught.value) == "not a file of `decisions save`"
    assert caught.value.__context__ is None


def test_the_file_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """What ``save`` prints, with the end of its line, ``compare`` reads."""
    text = text_of(FULL)
    monkeypatch.setattr(file_calc, "MAX_BYTES", len(text) + 1)
    assert text_of(FULL) == text
    parse(text.encode() + b"\n")
    with pytest.raises(NotSaved):
        parse(text.encode() + b"\n ")
    monkeypatch.setattr(file_calc, "MAX_BYTES", len(text))
    with pytest.raises(TooLarge):
        text_of(FULL)


def test_settings_as_deep_as_allowed_come_back() -> None:
    deepest: Any = {"a": 1}
    while not too_deep({"a": deepest}):
        deepest = {"a": deepest}
    made = Decisions([source(settings=deepest)])
    assert lines(made, parse(text_of(made).encode())) == []
