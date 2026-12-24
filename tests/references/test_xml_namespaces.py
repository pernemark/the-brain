"""The URLs of XML namespace declarations are no links (M09-17). Synthetic text, reserved hosts."""

from __future__ import annotations

import pytest

from brain.references.xml_namespace_calc import MAX_VALUE
from tests.references.support import parse_text, targets

NS = "http://ns.example.test/x"
XSD = "http://ns.example.test/x.xsd"
REAL = "https://real.example.test/page"
LINK = f"url:{REAL}"
NS_LINK = f"url:{NS}"
HEAD = """<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.example.test/POM/4.0.0"
         xmlns:xsi="http://www.example.test/2001/XMLSchema-instance"
         xsi:schemaLocation="http://maven.example.test/POM/4.0.0
                             http://maven.example.test/xsd/maven-4.0.0.xsd">
"""


def test_the_head_of_a_pom_gives_nothing() -> None:
    parsed = parse_text(HEAD + "</project>\n")
    assert parsed.references == ()
    assert parsed.dropped == ()


def test_a_url_element_of_the_pom_is_a_link() -> None:
    parsed = parse_text(f"{HEAD}  <url>{REAL}</url>\n</project>\n")
    assert [ref.target for ref in parsed.references] == [LINK]
    assert parsed.dropped == ()


@pytest.mark.parametrize(
    "attribute",
    [
        f'xmlns="{NS}"',
        f"xmlns='{NS}'",
        f'xmlns \t=\r\n "{NS}"',
        f'xmlns:a="{NS}"',
        f"xmlns:my.pre-fix2='{NS}'",
        f'targetNamespace="{NS}"',
        f'xsi:schemaLocation="{NS} {XSD}"',
        f'xsi:schemaLocation="{NS} {XSD} {NS}2 {XSD}2\n {NS}3 {XSD}3"',
        f'xsi:noNamespaceSchemaLocation="{XSD}"',
        f"s.i-2:schemaLocation = '{NS} {XSD}'",
        f'xmlns="{NS}" xmlns:b="{XSD}"',
        f'targetNamespace="{NS}" xmlns:t="{NS}"',
        # Refused URLs and every link pattern inside a value: nothing given, nothing counted.
        'xmlns="http://user:secret@ns.example.test/"',
        'xmlns="http://bad_host/"',
        f'xmlns="[a]({NS})"',
        'xmlns="[a](docs/x.md)"',
        f"xmlns='href=\"{NS}\"'",
    ],
)
def test_a_declaration_gives_only_the_real_links(attribute: str) -> None:
    parsed = parse_text(f'<a {attribute} href="{REAL}">\n')
    assert [ref.target for ref in parsed.references] == [LINK]
    assert parsed.dropped == ()


@pytest.mark.parametrize(
    "text",
    [
        f'<a XMLNS="{NS}">',
        f'<a xmlnS:a="{NS}">',
        f'<a targetnamespace="{NS}">',
        f'<a data-xmlns="{NS}">',
        f'<a data.xmlns="{NS}">',
        f'<a a:xmlns="{NS}">',
        f'<a myxmlns="{NS}">',
        f'<a mytargetNamespace="{NS}">',
        f"<a xmlns={NS}>",
        f'<a xmlns="{NS}',
        f"<a xmlns='{NS}\">",
        f'<a xsi:SchemaLocation="{NS}">',
    ],
)
def test_other_attributes_give_their_links_as_before(text: str) -> None:
    assert targets(text) == [NS_LINK]


@pytest.mark.parametrize(("length", "found"), [(MAX_VALUE, []), (MAX_VALUE + 1, [NS_LINK])])
def test_the_bound_of_a_value(length: int, found: list[str]) -> None:
    value = "a" * (length - len(NS) - 1) + " " + NS
    assert len(value) == length
    assert targets(f'<a xsi:schemaLocation="{value}">') == found


@pytest.mark.parametrize(
    "text",
    [
        # An opening without its closing quote, in a sentence, and a quote further on (M12-42).
        f'Write xmlns=" first, see {REAL} and "more".',
        f'Write xmlns:a=" first, see {REAL} and "more".',
        f"Write targetNamespace=' first, see {REAL} and that's it.",
        f'xmlns=" first\t{REAL}"',
        f'xmlns="\r\n{REAL}"',
        f'out = "xsi:schemaLocation=" + name  # <{REAL}> "x"',
        f'xsi:noNamespaceSchemaLocation="<a href={REAL} x="1">',
    ],
)
def test_an_opening_without_a_value_hides_no_link(text: str) -> None:
    assert targets(text) == [LINK]


def test_a_value_that_holds_an_angle_bracket_is_not_one() -> None:
    assert targets(f'<a xmlns="<{NS}>" href="{REAL}">') == [NS_LINK, LINK]


def test_a_declaration_inside_a_value_takes_nothing_behind_it() -> None:
    link = "https://link.test/a"
    text = f"""<r a:schemaLocation="x b:schemaLocation='y" href="{link}" title='z'/>"""
    assert targets(text) == [f"url:{link}"]


def test_an_include_names_a_document() -> None:
    text = f'<xs:include schemaLocation="{REAL}.xsd"/>'
    assert targets(text) == [f"{LINK}.xsd"]


@pytest.mark.parametrize(
    "text",
    [
        f'<a xmlns="{NS}">{REAL}</a>',
        f"<a xmlns='{NS}'>{REAL}</a>",
        f"<a xmlns='{NS}',{REAL}>",
        f"<a xmlns=''>{REAL}",
    ],
)
def test_a_url_after_the_closing_quote_is_found(text: str) -> None:
    assert targets(text) == [LINK]


def test_the_same_url_is_found_once_at_the_link() -> None:
    parsed = parse_text(f'<a xmlns="{NS}"/>\n\nsee {NS} and [n]({NS})\n')
    assert [ref.target for ref in parsed.references] == [NS_LINK]


def test_other_references_inside_a_value_stay() -> None:
    text = 'xmlns="ABC-12 `a/b.md` [[Page]]"'
    assert targets(text, frozenset({"ABC"})) == ["issue:ABC-12", "path:a/b.md", "wiki:Page"]


def test_other_references_inside_a_recognised_value_stay() -> None:
    text = 'xsi:schemaLocation="ABC-12 `a/b.md` [[Page]]"'
    assert targets(text, frozenset({"ABC"})) == ["issue:ABC-12", "path:a/b.md", "wiki:Page"]
