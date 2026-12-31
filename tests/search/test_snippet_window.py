"""The snippet of a passage is the window that shows most of the query (M12-122 criteria 1 to 3, 6
and 7), also with the words as they were written (M12-126 criteria 2 and 5). Pure; every text is
invented."""

from __future__ import annotations

import random
import re
import sys
from fractions import Fraction
from types import FrameType
from typing import Any

import pytest

from brain.search import snippet_calc
from brain.search.place_calc import shown
from brain.search.snippet_calc import query_words, snippet, window

FILL = "z" * 400 + " "


@pytest.mark.parametrize(
    ("body", "text", "start"),
    [
        # Common words stand before the rare one: the rare one is shown.
        ("the is of " + FILL + "quince", "what is the yield of the quince", 311),
        # The rare word twice, once beside another word of the query.
        ("quince " + FILL + "quince yield", "quince yield", 308),
        # Two windows alike: the first.
        ("a" * 150 + " quince " + FILL + "quince", "quince", 51),
        # A word at the very start and at the very end.
        ("quince " + FILL, "quince", 0),
        (FILL + "quince", "quince", 301),
        # A query of punctuation, one of no word that is there, and an empty one: the start.
        (FILL + "?! quince", "?! ...", 0),
        (FILL + "quince", "medlar", 0),
        (FILL + "quince", " ", 0),
        # A text shorter than the window.
        ("the quince", "quince", 0),
        ("", "quince", 0),
        # A word that the window would cut at its end does not count: "medlar" ends 304
        # characters after the start of the first window, which therefore shows one word of two.
        ("quince " + "z" * 290 + " medlar " + FILL + "quince medlar", "quince medlar", 606),
    ],
)
def test_the_choice(body: str, text: str, start: int) -> None:
    assert snippet(body, text) == body[start : start + 300]


def test_a_word_counts_its_length_squared_divided_by_its_occurrences() -> None:
    # Three short words are 3 * 4, the long one 36: the long one.
    body = "of on at " + FILL + "quince"
    assert window(body, ["of", "on", "at", "quince"]).endswith("quince")
    # The long one in ten places counts 3.6 in each window, one of the short ones 4.
    body = "quince " * 10 + FILL + "of"
    assert window(body, ["of", "quince"]).endswith("of")


def test_a_word_is_counted_once_in_a_window() -> None:
    body = "pear " * 3 + FILL + "quince"
    assert window(body, ["pear", "quince"]).endswith("quince")


def test_the_window_from_a_token_as_it_stands_is_shown_when_no_other_shows_as_much() -> None:
    # "(pear)" stands as the query writes it, "(fig)" does not: the window that begins 100 before
    # "(pear)" holds all three words, and none that begins 100 before a word does.
    body = "n" * 100 + "fig" + "z" * 97 + "(pear)" + "z" * 188 + "medlar" + "n" * 400
    assert snippet(body, "(fig) (pear) medlar") == body[100:400]


@pytest.mark.parametrize(
    ("token", "words"),
    [
        ("C++?", ["C", "C++"]),
        ("(C++)", ["C", "C++"]),
        ('"C#",', ["C", "C#"]),
        (".NET.", ["NET", ".NET"]),
        ("`C++`\u2026", ["C", "C++"]),
        ("\u00abC#\u00bb!;:", ["C", "C#"]),
        ("harvest?", ["harvest"]),
        ("(pear)", ["pear"]),
        ("foo()", ["foo"]),
        ("?!", []),
    ],
)
def test_the_words_of_a_token_as_it_was_written(token: str, words: list[str]) -> None:
    assert query_words(token) == words


@pytest.mark.parametrize(
    ("body", "query", "start"),
    [
        # The written form, with the bare word earlier: the place that has both.
        ("int c; " + FILL + "C++ " + FILL, "Is it built with C++?", 308),
        ("a c " + FILL + "C# " + FILL, '("C#")', 305),
        ("net " + FILL + "the .NET " + FILL, ".NET.", 309),
        # The written form absent: the first, as for the bare word.
        ("int c; " + FILL + "c " + FILL, "C++", 0),
        ("a c " + FILL + "c " + FILL, "C#", 0),
        ("net " + FILL + "net " + FILL, ".NET", 0),
        # Both close together: the first window holds both.
        (FILL + "int c; C++ " + FILL, "C++", 305),
        (FILL + "a c C# " + FILL, "C#", 303),
        (FILL + "a net .NET " + FILL, ".NET", 303),
    ],
)
def test_a_word_is_also_looked_for_as_it_was_written(body: str, query: str, start: int) -> None:
    assert snippet(body, query) == body[start : start + 300]


def _occurrences(body: str, word: str) -> list[int]:
    return [m.start() for m in re.finditer(re.escape(word), body, re.IGNORECASE)]


def _sum(body: str, words: list[str], start: int) -> Fraction:
    total = Fraction()
    for word in words:
        found = _occurrences(body, word)
        if any(start <= at and at + len(word) <= start + 300 for at in found):
            total += Fraction(len(word) ** 2, len(found))
    return total


def _plain(body: str, text: str) -> str:
    """Every candidate window tried, and the one of the first token of the text as it stands."""
    words = query_words(text)
    starts = sorted({max(at - 100, 0) for word in words for at in _occurrences(body, word)})
    best = max(starts, key=lambda start: _sum(body, words, start), default=0)
    tokens = text.split()[:32]
    first = [at for token in tokens for at in _occurrences(body, token)]
    if starts and first:
        of_main = max(min(first) - 100, 0)
        if _sum(body, words, of_main) > _sum(body, words, best):
            best = of_main
    return body[best : best + 300]


def test_random_texts_show_the_best_window_and_never_less_than_from_the_first_word() -> None:
    pieces = ["a", "an", "the", "pear", "(pear)", "Quince", "İ", "é", "\U0001f350", "?", "of,"]
    pieces += ["z" * length for length in (7, 40, 90, 200)]
    chance = random.Random(122)
    for _ in range(600):
        body = " ".join(chance.choices(pieces, k=chance.randrange(0, 60)))
        text = " ".join(chance.choices([*pieces[:-4], "absent"], k=chance.randrange(1, 6)))
        cut = snippet(body, text)
        assert cut == _plain(body, text), (body, text)
        words = query_words(text)
        tokens = "|".join(re.escape(token) for token in text.split())
        found = re.search(tokens, body, re.IGNORECASE)
        of_main = 0 if found is None else max(found.start() - 100, 0)
        assert _sum(body, words, body.find(cut)) >= _sum(body, words, of_main)


@pytest.mark.parametrize("before", ["\U0001f350" * 200, "e\u0301" * 200, "İ" * 400])
def test_positions_are_those_of_the_text_itself(before: str) -> None:
    body = before + " QUINCE " + "n" * 400
    start = body.index("QUINCE") - 100
    assert snippet(body, "quince") == body[start : start + 300]
    _, cut = _place(before, "quince")
    assert cut == body[start : start + 300]


def _place(before: str, text: str) -> tuple[tuple[str, ...], str]:
    second = before + " QUINCE " + "n" * 400
    body = "\n\n".join(("cellar", second, "orchard"))
    anchors = ("slide=1", "slide=2", "slide=3")
    found = shown(anchors, body, [0, 8, 8 + len(second) + 2], text)
    assert found is not None
    return found


def test_a_window_is_held_within_its_place() -> None:
    anchors = ("slide=1", "slide=2", "slide=3")
    body = "alpha " * 30 + "\n\n" + "quince then more" + "\n\n" + "omega " * 30
    assert shown(anchors, body, [0, 182, 200], "quince omega") == (
        ("slide=2",),
        "quince then more",
    )


def _lines(body: str, words: list[str]) -> int:
    """The lines of ``snippet_calc`` that are run to choose a window: a count of steps."""
    count = 0

    def trace(frame: FrameType, event: str, arg: Any) -> Any:
        nonlocal count
        if frame.f_code.co_filename != snippet_calc.__file__:
            return None
        count += event == "line"
        return trace

    before = sys.gettrace()
    sys.settrace(trace)
    try:
        window(body, words)
    finally:
        sys.settrace(before)
    return count


def test_the_work_grows_with_the_occurrences_not_with_them_times_the_windows() -> None:
    # The worst texts of a chunk: 32 words that all stand everywhere, 4,000 windows to choose from.
    nested = ["a" * length for length in range(1, 33)]
    letters = "abcdefghijklmnopqrstuvwxyz012345"
    # 64 words: each letter as a word and as it was written.
    written = [f"{letter}+" for letter in letters]
    for body, words in (
        ("a" * 4000, nested),
        (letters * 125, list(letters)),
        ("".join(written) * 62, [*letters, *written]),
    ):
        occurrences = sum(len(_occurrences(body, word)) for word in words)
        assert 3_900 < occurrences < 17_000
        assert _lines(body, words) < 5 * occurrences + 2 * len(body) + 20 * len(words)
