"""Pure Maven rules (M09-4 criteria 5 and 6): interpolation, versions, module paths."""

from __future__ import annotations

import time

import pytest

from brain.references.maven_policy import (
    coordinate,
    interpolate,
    module_path,
    valid_pom_path,
    version_qualifier,
)


def lookup_of(values: dict[str, str]):  # type: ignore[no-untyped-def]
    return values.get


def test_plain_and_simple_replacement() -> None:
    assert interpolate("1.0", lookup_of({})) == "1.0"
    assert interpolate("${a}-${b}", lookup_of({"a": "x", "b": "y"})) == "x-y"


def test_nested_and_unknown() -> None:
    values = {"a": "${b}", "b": "${c}.1", "c": "2"}
    assert interpolate("${a}", lookup_of(values)) == "2.1"
    assert interpolate("${nope}", lookup_of(values)) is None
    assert interpolate("${env.HOME}", lookup_of({})) is None
    assert interpolate("${bad name}", lookup_of({"bad name": "x"})) is None
    assert interpolate("${}", lookup_of({"": "x"})) is None


def test_cycles_and_self_reference() -> None:
    assert interpolate("${a}", lookup_of({"a": "${b}", "b": "${a}"})) is None
    assert interpolate("${a}", lookup_of({"a": "x${a}"})) is None


def test_unclosed_brace() -> None:
    assert interpolate("${a", lookup_of({"a": "x"})) is None
    assert interpolate("a${", lookup_of({})) is None


def chain(levels: int) -> dict[str, str]:
    values = {f"p{i}": f"${{p{i + 1}}}" for i in range(1, levels)}
    values[f"p{levels}"] = "end"
    return values


def test_eight_levels_resolve_and_nine_do_not() -> None:
    assert interpolate("${p1}", lookup_of(chain(8))) == "end"
    assert interpolate("${p1}", lookup_of(chain(9))) is None


def test_exponential_definition_is_bounded() -> None:
    values = {f"n{i}": f"${{n{i + 1}}}${{n{i + 1}}}" for i in range(30)}
    values["n30"] = "x" * 100
    started = time.monotonic()
    assert interpolate("${n0}", lookup_of(values)) is None
    assert time.monotonic() - started < 1


def test_replacement_count_and_length_bounds() -> None:
    values = {"a": "x"}
    assert interpolate("${a}" * 64, lookup_of(values)) == "x" * 64
    assert interpolate("${a}" * 65, lookup_of(values)) is None
    assert interpolate("${a}", lookup_of({"a": "y" * 1024})) == "y" * 1024
    assert interpolate("${a}", lookup_of({"a": "y" * 1025})) is None
    assert interpolate("z" * 1025, lookup_of({})) is None


def test_coordinate_and_version() -> None:
    assert coordinate("org.example-a_1") == "org.example-a_1"
    for bad in (None, "", "a b", "a:b", "a/b", "x" * 256, "ä"):
        assert coordinate(bad) is None
    assert coordinate("x" * 255) is not None
    assert version_qualifier("[1.0,2.0)") == "[1.0,2.0)"
    for bad in (None, "", "1 0", "1\n", "${v}", "x" * 256, "é", "\x7f"):
        assert version_qualifier(bad) is None
    assert version_qualifier("x" * 255) is not None


@pytest.mark.parametrize(
    ("pom", "module", "expected"),
    [
        ("pom.xml", "child", "child/pom.xml"),
        ("services/api/pom.xml", "child", "services/api/child/pom.xml"),
        ("services/api/pom.xml", "../sibling", "services/sibling/pom.xml"),
        ("services/api/pom.xml", "sub/pom-alt.xml", "services/api/sub/pom-alt.xml"),
        ("services/api/pom.xml", "../../x", "x/pom.xml"),
        ("services/api/pom.xml", "../..", "pom.xml"),
        ("pom.xml", ".", "pom.xml"),
        ("services/api/pom.xml", "../../escape/..", "pom.xml"),
        ("services/api/pom.xml", "../../../escape", None),
        ("pom.xml", "../escape", None),
        ("pom.xml", "/abs", None),
        ("pom.xml", "a\\b", None),
        ("pom.xml", "a//b", None),
        ("pom.xml", "child/", None),
        ("pom.xml", "", None),
        ("pom.xml", "C:x", None),
        ("pom.xml", "a/b:ads", None),
        ("pom.xml", "a/...", None),
        ("pom.xml", "a/ ", None),
        ("pom.xml", "a/b.", None),
        ("pom.xml", "a\x00b", None),
        ("pom.xml", "ä", None),
        ("pom.xml", "a\u00a0b", None),
        ("pom.xml", "a/" + "b" * 1100, None),
    ],
)
def test_module_paths(pom: str, module: str, expected: str | None) -> None:
    assert module_path(pom, module) == expected


def test_pom_path_rules() -> None:
    assert valid_pom_path("a/b/pom.xml")
    for bad in (
        "",
        "/a",
        "a/../b",
        "a/./b",
        "a//b",
        "a\\b",
        "C:/x",
        "a/\x00",
        3,
        None,
        "ä/pom.xml",
    ):
        assert not valid_pom_path(bad)
