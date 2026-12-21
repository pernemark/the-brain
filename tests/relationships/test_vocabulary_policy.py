"""M09-2 criterion 2: the vocabulary and its predicates (pure)."""

from __future__ import annotations

import pytest

from brain.relationships import vocabulary_policy as v


class Text(str):
    """A str subclass: refused everywhere."""


def test_listed_values() -> None:
    assert (
        frozenset(
            {"links_to", "mentions", "defines", "depends_on", "manages"}
            | {"has_parent", "has_module", "uses", "related_to"}
        )
        == v.PREDICATES
    )
    assert frozenset({"link", "issue_key", "maven_pom", "openapi", "sql_migration", "scip"}) == (
        v.EXPLICIT_METHODS
    )
    assert frozenset({"embedding", "co_reference"}) == v.INFERRED_METHODS
    assert frozenset({"explicit", "candidate", "confirmed", "rejected"}) == v.REVIEW_STATUSES
    assert v.MAX_QUALIFIER_BYTES == 1024
    assert v.MAX_CLAIMS == v.MAX_EDGES == 10_000


def test_set_relations() -> None:
    assert v.SINGLE_VALUED <= v.PREDICATES
    assert not v.EXPLICIT_METHODS & v.INFERRED_METHODS


@pytest.mark.parametrize("name", sorted(v.PREDICATES))
def test_every_predicate_is_accepted(name: str) -> None:
    assert v.is_predicate(name)


@pytest.mark.parametrize("name", sorted(v.EXPLICIT_METHODS | v.INFERRED_METHODS))
def test_every_method_is_accepted(name: str) -> None:
    assert v.is_method(name)
    assert v.is_inferred(name) is (name in v.INFERRED_METHODS)


@pytest.mark.parametrize(
    "value", ["Links_to", "links-to", "", " links_to", "links_to ", Text("links_to"), None, 3, b"x"]
)
def test_near_misses_are_not_predicates_or_methods(value: object) -> None:
    assert not v.is_predicate(value)
    assert not v.is_method(value)
    assert not v.is_method(Text("link"))


@pytest.mark.parametrize(
    "key",
    [
        "url:example.test/a",
        "maven:g:a",
        "asset:0d3f",
        "a:b",
        "x_1:rest with space",
        "u" * 32 + ":x",
    ],
)
def test_object_keys_accepted(key: str) -> None:
    assert v.is_object_key(key)


@pytest.mark.parametrize(
    "key",
    [
        "URL:x",
        "url:",
        "url: ",
        "url:\t",
        "url",
        ":x",
        "1url:x",
        "u" * 33 + ":x",
        "url:a\nb",
        "url:a\x00b",
        "url:a\x7fb",
        "url:\ud800",
        "url:" + "x" * 2045,
        Text("url:x"),
        None,
        b"url:x",
    ],
)
def test_object_key_near_misses_are_refused(key: object) -> None:
    assert not v.is_object_key(key)


def test_a_key_of_exactly_the_limit_is_accepted() -> None:
    assert v.is_object_key("url:" + "x" * 2044)
