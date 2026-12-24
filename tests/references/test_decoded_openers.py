"""Only the text itself begins a link, never a decoded character reference (M12-74). Synthetic text
with reserved example hosts."""

from __future__ import annotations

import pytest

from brain.references.html_link_calc import decode_references, decoded_position
from tests.references.support import parse_text, targets


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # A "](", a URL's "](" and an "href=" that only decoding makes.
        ("[x](a&#93;(b)", ["rel:a"]),
        ("https://e.org/a&#93;(b) z", ["url:https://e.org/a"]),
        ('[x](https://h.test/?href&#61;"y")', ["url:https://h.test/?href="]),
        ("https://h.test/a?&#104;ref='y' z", ["url:https://h.test/a?href='y"]),
        # The "href=" is in the text itself: as before.
        ('[x](q&#32;href="y")', ["rel:q", "rel:y"]),
    ],
)
def test_a_decoded_character_begins_no_link(text: str, expected: list[str]) -> None:
    assert targets(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "[x](&#32; p&#38;q)",
        "[x](&#32;p)",
        "[x]( \t&#9;p)",
        "[x](<&#32;p>)",
        "[x]: &#32;p",
        "<a href=&#32;p>",
        '<a href="&#32;p">',
        "<a href=&#123;p}>",  # a template's brace, as before
    ],
)
def test_white_space_made_at_the_start_of_a_target_ends_it(text: str) -> None:
    parsed = parse_text(text)
    assert parsed.references == ()
    assert parsed.dropped == ()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # A target that begins with a reference for a letter is one target, found once.
        ("[x](&#112;q)", ["rel:pq"]),
        ("[x](&#104;ttps://h.test/a)", ["url:https://h.test/a"]),
        ('<a href="&#112;q">', ["rel:pq"]),
        ("<a href=&#112;q>", ["rel:pq"]),
        # Beginnings behind a reference are carried over to the decoded text.
        ("[a](&#38;) [b](c) [d]: e", ["rel:&", "rel:c"]),
        ('[a](&#38;) <a href="c"> <a href=d>', ["rel:&", "rel:c", "rel:d"]),
        ("<a href=p&#32;q> <a href=r>", ["rel:p", "rel:r"]),
    ],
)
def test_the_beginnings_of_the_text_are_kept(text: str, expected: list[str]) -> None:
    assert targets(text) == expected


def test_a_namespace_value_behind_a_reference_makes_no_link() -> None:
    assert targets('[a](x&#38;y) xmlns="https://h.test/ns"') == ["rel:x&y"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("<a/href=x>", "rel:x"),  # as HTML reads it
        ("<a href=p&#129;q>", "rel:p"),  # a control character ends the target
    ],
)
def test_as_html_reads_it(text: str, expected: str) -> None:
    assert targets(text) == [expected]


class _Counted(list[int]):
    reads = 0

    def __getitem__(self, index: object) -> int:  # type: ignore[override]
        self.reads += 1
        return super().__getitem__(index)  # type: ignore[call-overload, no-any-return]


@pytest.mark.parametrize("count", [1_000, 100_000])
def test_carrying_a_position_over_does_not_read_all_references(count: int) -> None:
    text = "&#38;" * count
    _, (ends, shorter) = decode_references(text, [(0, len(text))], "&")
    ends, shorter = _Counted(ends), _Counted(shorter)
    assert decoded_position((ends, shorter), 5 * (count - 1)) == count - 1
    assert ends.reads + shorter.reads <= 3 * count.bit_length()
