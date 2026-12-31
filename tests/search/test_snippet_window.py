"""The snippet of a passage is the window that shows most of the query (M12-122 criteria 1 to 3, 6
and 7) and has room after its words (M12-126 criteria 2, 3, 5 and 6). Pure; every text is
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


def _ends(room: int, after: str = " " + "z" * 400) -> str:
    """A text whose first window holds "fig" and "quince" with ``room`` characters after it."""
    return "fig " + "n" * (300 - room - len("fig  quince")) + " quince" + after


@pytest.mark.parametrize(
    ("body", "words", "start"),
    [
        # The common word further up wins only if the rare one has room in its window: 60
        # characters after its end, one fewer counts half.
        (_ends(59), ["fig", "quince"], 135),
        (_ends(60), ["fig", "quince"], 0),
        (_ends(61), ["fig", "quince"], 0),
        # The end of the text is room, however near; one more character and it is not.
        (_ends(10, ""), ["fig", "quince"], 0),
        (_ends(0, ""), ["fig", "quince"], 0),
        (_ends(0, " "), ["fig", "quince"], 194),
        # Two rare words that fit only without room for the second are still shown together.
        ("cherry " + FILL + "quince " + "n" * 180 + " medlar " + FILL, "cqm", 308),
        # A word twice in one window, once with room, counts whole there: more than "sloe".
        ("sloe " + FILL + "quince " + "n" * 180 + " quince " + FILL, ["sloe", "quince"], 306),
        # Two occurrences that one window just holds are counted once there: less than "pears".
        ("quince" + "n" * 288 + "quince " + FILL + "pears", ["pears", "quince"], 602),
    ],
)
def test_room_after_a_word(body: str, words: list[str] | str, start: int) -> None:
    if words == "cqm":
        words = ["cherry", "quince", "medlar"]
    assert window(body, list(words)) == body[start : start + 300]


@pytest.mark.parametrize(
    ("body", "query", "start"),
    [
        # The written form, with the bare word earlier: the place that has both.
        ("int c; " + FILL + "C++ " + FILL, "C++", 308),
        ("a c " + FILL + "C# " + FILL, "C#", 305),
        ("net " + FILL + "the .NET " + FILL, ".NET", 309),
        # The written form absent: chosen from as before.
        ("int c; " + FILL + "c " + FILL, "C++", 0),
        # Both close together: the first window holds both.
        (FILL + "int c; C++ " + FILL, "C++", 305),
        # Brackets that the text does not have.
        (FILL + "pear " + FILL, "(pear)", 301),
    ],
)
def test_a_word_is_also_looked_for_as_it_was_written(body: str, query: str, start: int) -> None:
    assert snippet(body, query) == body[start : start + 300]


def test_a_token_as_it_stands_is_a_word_of_its_own() -> None:
    # "(pear)" stands as the query writes it, "(fig)" does not: the window that begins 100 before
    # "(pear)" holds all three words, and none that begins 100 before a bare word does.
    body = "n" * 100 + "fig" + "z" * 97 + "(pear)" + "z" * 188 + "medlar" + "n" * 400
    assert snippet(body, "(fig) (pear) medlar") == body[100:400]


def _occurrences(body: str, word: str) -> list[int]:
    return [m.start() for m in re.finditer(re.escape(word), body, re.IGNORECASE)]


def _sum(body: str, words: list[str], start: int) -> Fraction:
    total = Fraction()
    end = start + 300
    for word in words:
        found = _occurrences(body, word)
        held = [at for at in found if start <= at and at + len(word) <= end]
        if held:
            roomy = any(min(at + len(word) + 60, len(body)) <= end for at in held)
            total += Fraction(len(word) ** 2, len(found)) * (1 if roomy else Fraction(1, 2))
    return total


def _plain(body: str, text: str) -> str:
    """Every candidate window tried."""
    words = query_words(text)
    starts = sorted({max(at - 100, 0) for word in words for at in _occurrences(body, word)})
    best = max(starts, key=lambda start: _sum(body, words, start), default=0)
    return body[best : best + 300]


@pytest.mark.parametrize("seed", [122, 126])
def test_random_texts_show_the_best_window_and_never_less_than_from_the_first_word(
    seed: int,
) -> None:
    pieces = ["a", "an", "the", "pear", "(pear)", "Quince", "İ", "é", "\U0001f350", "?", "of,"]
    pieces += ["c", "C++", "C#", ".NET", "net", "w" * 250, "v" * 310]
    fill = ["z" * length for length in (7, 40, 90, 200)]
    chance = random.Random(seed)
    for _ in range(600):
        body = " ".join(chance.choices([*pieces, *fill], k=chance.randrange(0, 60)))
        text = " ".join(chance.choices([*pieces, "absent"], k=chance.randrange(1, 6)))
        cut = snippet(body, text)
        assert cut == _plain(body, text), (body, text)
        words = query_words(text)
        # The first place of a token that holds a word, as it was written (M12-122 criterion 2).
        tokens = [token for token in text.split() if query_words(token)]
        first = [at for token in tokens for at in _occurrences(body, token)]
        of_first = max(min(first, default=0) - 100, 0)
        assert _sum(body, words, body.find(cut)) >= _sum(body, words, of_first)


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
    written = [f"{letter}." for letter in letters]
    for body, words in (
        ("a" * 4000, nested),
        (letters * 125, list(letters)),
        ("".join(written) * 62, [*letters, *written]),
    ):
        occurrences = sum(len(_occurrences(body, word)) for word in words)
        assert 3_900 < occurrences < 17_000
        assert _lines(body, words) < 5 * occurrences + 2 * len(body) + 20 * len(words)
