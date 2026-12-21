"""OpenAPI rules, pure (M09-5 criterion 5). Synthetic inputs only."""

from __future__ import annotations

import pytest

from brain.references.openapi_policy import (
    component_name,
    is_openapi_version,
    json_form,
    operation_id,
    path_template,
    percent_decode,
    ref_target,
)

DOC = "services/api/openapi.yaml"


@pytest.mark.parametrize(
    ("openapi", "swagger", "ok"),
    [
        ("3.0.0", None, True),
        ("3.1.0", None, True),
        ("3.2.0", None, True),
        ("3.10.12", None, True),
        ("3.1.0-rc0", None, False),
        ("3.1", None, False),
        ("3.0", None, False),
        ("4.0.0", None, False),
        ("3.1.12345", None, False),
        (None, "2.0", True),
        (None, "2.1", False),
        (None, "2", False),
        ("3.1.0", "2.0", False),
        (None, None, False),
    ],
)
def test_versions(openapi: str | None, swagger: str | None, ok: bool) -> None:
    assert is_openapi_version(openapi, swagger) is ok


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("/items", "/items"),
        ("/", "/"),
        ("/items/{id}", "/items/{}"),
        ("/items/{id}/sub/{sub_id}", "/items/{}/sub/{}"),
        ("/a/{id}.json", "/a/{}.json"),
        ("/a/{", None),
        ("/a/{b{c}}", None),
        ("/a/{}", None),
        ("/a/{b/c}", None),
        ("/a/b}", None),
        ("/a?x", None),
        ("/a#x", None),
        ("items", None),
        ("", None),
        ("/a b", None),
        ("/ä", None),
        ("/" + "a" * 1024, None),
        ("/" + "a" * 1023, "/" + "a" * 1023),
        ("/{" + "n" * 255 + "}", "/{}"),
        ("/{" + "n" * 256 + "}", None),
    ],
)
def test_templates(key: str, expected: str | None) -> None:
    assert path_template(key) == expected


def test_operation_ids_and_component_names() -> None:
    assert operation_id("listItems") == "listItems"
    for bad in (None, "", "a b", "ä", "x" * 256):
        assert operation_id(bad) is None
    assert component_name("a.B-c_1")
    for bad in ("", "a b", "a/b", "ä", "x" * 256):
        assert not component_name(bad)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("My%20Item", "My Item"),
        ("a%2fb", "a/b"),
        ("%C3%A4", "\u00e4"),
        ("plain", "plain"),
        ("\u00e4", "\u00e4"),
        ("%zz", None),
        ("%", None),
        ("%4", None),
        ("%C3%28", None),
        ("%FF", None),
        ("\ud800", None),
    ],
)
def test_percent_decode(value: str, expected: str | None) -> None:
    assert percent_decode(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("#/components/schemas/Item", (f"{DOC}#/components/schemas/Item", None)),
        ("#/components/schemas/My%20Item", (f"{DOC}#/components/schemas/My Item", None)),
        ("#", (DOC, None)),
        ("", (DOC, None)),
        ("other.yaml", ("services/api/other.yaml", None)),
        ("./other.yaml#/X", ("services/api/other.yaml#/X", None)),
        (
            "../common/errors.yaml#/components/responses/NotFound",
            ("services/common/errors.yaml#/components/responses/NotFound", None),
        ),
        ("my%20file.yaml", ("services/api/my file.yaml", None)),
        ("https://example.org/s.yaml#/X", (None, "remote")),
        ("http://example.org/s.yaml", (None, "remote")),
        ("file:///etc/x.yaml", (None, "remote")),
        ("urn:x:y", (None, "remote")),
        ("//example.org/s.yaml", (None, "remote")),
        ("C:/x.yaml", (None, "remote")),
        ("../../../x.yaml", (None, "path")),
        ("/abs.yaml", (None, "path")),
        ("a\\b.yaml", (None, "path")),
        ("a//b.yaml", (None, "path")),
        ("a?x=1.yaml", (None, "invalid")),
        ("a%3Fx.yaml", (None, "invalid")),
        ("a%zz.yaml", (None, "invalid")),
        ("#components/schemas/X", (None, "invalid")),
        ("#/a%zz", (None, "invalid")),
        ("#/a%C3%28", (None, "invalid")),
        ("#/a%00b", (None, "invalid")),
        ("#/a%0Ab", (None, "invalid")),
        ("#/" + "a" * 2100, (None, "too_long")),
    ],
)
def test_ref_targets(value: str, expected: tuple[str | None, str | None]) -> None:
    assert ref_target(value, DOC) == expected


def test_fragment_is_kept_as_decoded_without_pointer_rewriting() -> None:
    assert ref_target("#/a~1b/c~0d", DOC) == (f"{DOC}#/a~1b/c~0d", None)


def test_json_tab_rule() -> None:
    assert json_form('{\n\t"a": \t1,\n\t"b": "x"\n}') == '{\n "a":  1,\n "b": "x"\n}'
    assert json_form('  \n{"a":\t"b"}') == '  \n{"a": "b"}'
    assert json_form('{"a": "b\\"\tc"}') is None
    assert json_form('{"a": "b\tc"}') is None
    assert json_form('{"a": "b\\\\", "c":\t1}') == '{"a": "b\\\\", "c": 1}'
    # YAML form is passed unchanged, tabs and all.
    assert json_form("a:\t1\n") == "a:\t1\n"
    assert json_form("[\t1]") == "[\t1]"
    # The same length keeps lines and columns.
    text = '{\t"a":\t[1,\t2]}'
    converted = json_form(text)
    assert converted is not None
    assert len(converted) == len(text)
