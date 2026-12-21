"""The shared reference model (M09-3 criterion 1). Synthetic values only."""

from __future__ import annotations

from typing import Any

import pytest

from brain.extraction import LineAnchor, PageAnchor
from brain.references import (
    DROP_REASONS,
    MAX_REFERENCES,
    REFERENCE_KINDS,
    REFUSAL_REASONS,
    TARGET_PREFIXES,
    InvalidReference,
    Parsed,
    ParseRefused,
    Reference,
)

A = LineAnchor(1, 2)
GOOD = Reference("url", "url:https://example.org/", A)


class StrSub(str):
    pass


class IntSub(int):
    pass


class AnchorSub(LineAnchor):
    pass


def test_constants() -> None:
    assert set(TARGET_PREFIXES) == REFERENCE_KINDS
    assert TARGET_PREFIXES["url"] == "url:"
    with pytest.raises(TypeError):
        TARGET_PREFIXES["url"] = "x"  # type: ignore[index]
    assert {
        "too_large",
        "not_xml",
        "dtd",
        "not_a_pom",
        "too_deep",
        "too_many_elements",
    } <= REFUSAL_REASONS  # M09-5 adds the YAML and OpenAPI reasons


def test_valid_reference_is_hashable_and_equal_by_value() -> None:
    other = Reference("url", "url:https://example.org/", LineAnchor(1, 2))
    assert other == GOOD
    assert hash(GOOD) == hash(other)
    assert Reference("path", "path:a/b.py", PageAnchor(1, 1), "v1").qualifier == "v1"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"kind": 1},
        {"kind": StrSub("url")},
        {"kind": "nope"},
        {"target": StrSub("url:https://example.org/")},
        {"target": "path:a/b.py"},
        {"target": "url:"},
        {"target": "url:a\nb"},
        {"target": "url:a\x00b"},
        {"target": "url:" + "a" * 2045},
        {"target": "url:\ud800"},
        {"target": "url:a\x85b"},
        {"anchor": AnchorSub(1, 2)},
        {"anchor": "line 1"},
        {"qualifier": "   "},
        {"qualifier": ""},
        {"qualifier": "a" * 1025},
        {"qualifier": "a\nb"},
        {"qualifier": 3},
    ],
)
def test_reference_refuses(kwargs: dict[str, Any]) -> None:
    fields: dict[str, Any] = {"kind": "url", "target": "url:https://example.org/", "anchor": A}
    fields.update(kwargs)
    with pytest.raises(InvalidReference) as caught:
        Reference(**fields)
    assert "example" not in str(caught.value)


def test_target_may_be_exactly_the_byte_limit() -> None:
    Reference("url", "url:" + "a" * 2044, A)


def test_invalid_reference_is_a_value_error() -> None:
    assert issubclass(InvalidReference, ValueError)


def test_parsed_accepts_a_valid_result() -> None:
    parsed = Parsed((GOOD,), (("credentials", 1), ("host", 2)), True)
    assert parsed.references == (GOOD,)
    assert parsed.truncated


@pytest.mark.parametrize(
    "args",
    [
        ([GOOD], (), False),
        ((object(),), (), False),
        ((GOOD,), [("host", 1)], False),
        ((GOOD,), (("host", 0),), False),
        ((GOOD,), (("host", -1),), False),
        ((GOOD,), (("nope", 1),), False),
        ((GOOD,), (("host", IntSub(1)),), False),
        ((GOOD,), ((StrSub("host"), 1),), False),
        ((GOOD,), (("host", True),), False),
        ((GOOD,), (("host", 1, 2),), False),
        ((GOOD,), (("scheme", 1), ("host", 1)), False),
        ((GOOD,), (("host", 1), ("host", 1)), False),
        ((GOOD,), (), 1),
        ((GOOD,) * (MAX_REFERENCES + 1), (), False),
    ],
)
def test_parsed_refuses(args: tuple[Any, ...]) -> None:
    with pytest.raises(InvalidReference):
        Parsed(*args)


def test_parsed_allows_the_reference_bound() -> None:
    Parsed((GOOD,) * MAX_REFERENCES)


def test_every_drop_reason_is_accepted() -> None:
    Parsed((), tuple((reason, 1) for reason in sorted(DROP_REASONS)))


def test_parse_refused_has_no_valid_reason_yet() -> None:
    with pytest.raises(InvalidReference):
        ParseRefused("anything")
    assert issubclass(ParseRefused, Exception)


@pytest.mark.parametrize(
    ("kind", "prefix"),
    [
        ("maven_artifact", "maven:"),
        ("maven_parent", "maven:"),
        ("maven_dependency", "maven:"),
        ("maven_managed", "maven:"),
        ("maven_module", "path:"),
    ],
)
def test_maven_kind_prefixes(kind: str, prefix: str) -> None:
    assert kind in REFERENCE_KINDS
    assert TARGET_PREFIXES[kind] == prefix
    assert Reference(kind, prefix + "x", A, "1").target == prefix + "x"
    other = "path:" if prefix == "maven:" else "maven:"
    with pytest.raises(InvalidReference):
        Reference(kind, other + "x", A)


def test_new_reasons() -> None:
    assert {"coordinates", "unresolved", "path", "version"} <= DROP_REASONS
    for reason in REFUSAL_REASONS:
        assert ParseRefused(reason).reason == reason


@pytest.mark.parametrize(
    ("kind", "prefix"),
    [
        ("openapi_operation", "api:"),
        ("openapi_component", "openapi:"),
        ("openapi_ref", "openapi:"),
    ],
)
def test_openapi_kind_prefixes(kind: str, prefix: str) -> None:
    assert kind in REFERENCE_KINDS
    assert TARGET_PREFIXES[kind] == prefix
    assert Reference(kind, prefix + "x", A).target == prefix + "x"
    other = "path:" if prefix == "api:" else "api:"
    with pytest.raises(InvalidReference):
        Reference(kind, other + "x", A)


def test_openapi_reasons() -> None:
    assert {"not_yaml", "alias", "not_openapi", "duplicate_key"} <= REFUSAL_REASONS
    assert {"remote", "template", "operation_id"} <= DROP_REASONS
