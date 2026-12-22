"""Criterion 11 of M04-4: ``title_policy.clean_title``. Every title here is synthetic."""

from __future__ import annotations

import unicodedata

import pytest

from brain.connectors.web.html_policy import parse_page
from brain.connectors.web.title_policy import clean_title
from brain.core import connector_api

BOUND = connector_api.MAX_TITLE_BYTES


def _ok(title: str | None) -> None:
    assert title is not None
    assert connector_api.text_ok(title, BOUND)
    assert unicodedata.normalize("NFC", title) == title


def test_plain_title() -> None:
    assert clean_title("Synthetic page") == "Synthetic page"


def test_whitespace_runs_become_one_space_and_are_trimmed() -> None:
    raw = "  A\t\tB\n\r\nC\x0b\x0cD\u00a0\u2003E\u3000F  "
    assert clean_title(raw) == "A B C D E F"


def test_line_and_paragraph_separators() -> None:
    assert clean_title("one\u2028two\u2029three") == "one two three"


@pytest.mark.parametrize("control", ["\x00", "\x01", "\x1f", "\x7f", "\x80", "\x9f"])
def test_controls_are_removed(control: str) -> None:
    title = clean_title(f"A{control}B")
    assert title == "AB"
    _ok(title)


def test_nul_is_removed() -> None:
    assert clean_title("Synthetic\x00 page\x00") == "Synthetic page"


@pytest.mark.parametrize("surrogate", [chr(0xD800), chr(0xDFFF), chr(0xDBFF)])
def test_lone_surrogates_are_removed(surrogate: str) -> None:
    title = clean_title(f"A{surrogate}B")
    assert title == "AB"
    _ok(title)


def test_a_surrogate_from_a_character_reference() -> None:
    facts = parse_page(b"<title>A&#xD800;B&#55296;C</title>", "utf-8", "brain")
    assert facts.title is not None
    title = clean_title(facts.title)
    _ok(title)
    assert title is not None
    assert "\ud800" not in title
    assert title.startswith("A")
    assert title.endswith("C")


@pytest.mark.parametrize("raw", ["", " ", "\t\n ", "\u2028\u2029", "\x00\x01", "\ud800"])
def test_empty_and_whitespace_only_titles_are_none(raw: str) -> None:
    assert clean_title(raw) is None


def test_a_long_title_in_four_byte_characters_is_cut_at_a_boundary() -> None:
    raw = "\U0001f600" * (BOUND // 4 + 10)
    title = clean_title(raw)
    _ok(title)
    assert title is not None
    assert title == "\U0001f600" * (BOUND // 4)
    assert len(title.encode("utf-8")) == BOUND


def test_an_unaligned_cut_drops_the_partial_character() -> None:
    raw = "a" + "\U0001f600" * (BOUND // 4 + 1)
    title = clean_title(raw)
    _ok(title)
    assert title is not None
    assert len(title.encode("utf-8")) == BOUND - 3
    assert title == "a" + "\U0001f600" * (BOUND // 4 - 1)


def test_the_bound_exactly_and_one_past() -> None:
    assert clean_title("x" * BOUND) == "x" * BOUND
    assert clean_title("x" * (BOUND + 1)) == "x" * BOUND


def test_result_is_nfc() -> None:
    decomposed = "e\u0301te\u0301"
    title = clean_title(decomposed)
    assert title == "\u00e9t\u00e9"
    _ok(title)


def test_raw_must_be_a_string() -> None:
    with pytest.raises(connector_api.InvalidValue):
        clean_title(b"title")  # type: ignore[arg-type]
