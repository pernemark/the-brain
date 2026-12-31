"""The snippet of a passage (``docs/work/M12-122.md``, ``docs/work/M08-4.md`` 6). Pure: no I/O.

It is the window of the text that shows most of the query. A window begins a little before an
occurrence of a word of the query; each word that it holds whole counts its length squared divided
by the number of its occurrences in the text, once a window; the first window wins a tie.

No cap on the occurrences: each is looked at once, and there are at most ``len(text) / len(word)``
of a word, so the work grows with the text and the words, not with their product by the windows.
Positions are those of the text itself: it is never case-folded, which could change its length.
"""

from __future__ import annotations

import math
import re
import unicodedata
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from itertools import accumulate
from typing import Final

SNIPPET_CHARS: Final = 300
SNIPPET_LEAD: Final = 100
MAX_QUERY_TOKENS: Final = 32

# What stands around a word in a sentence and is no part of it as written (``M12-126``).
_QUOTES: Final = "\"'`"
_SENTENCE_MARKS: Final = ".,;:!?\u2026"


def _bare(word: str) -> str:
    """``word`` without the punctuation and symbols at its two ends."""
    first, end = 0, len(word)
    while first < end and unicodedata.category(word[first])[0] in "PS":
        first += 1
    while first < end and unicodedata.category(word[end - 1])[0] in "PS":
        end -= 1
    return word[first:end]


def _around(mark: str) -> bool:
    """Whether ``mark`` is a quotation mark or a bracket."""
    return mark in _QUOTES or unicodedata.category(mark) in ("Ps", "Pe", "Pi", "Pf")


def _written(token: str) -> str:
    """``token`` without the quotation marks and brackets at its two ends and the marks of a
    sentence at its end."""
    first, end = 0, len(token)
    while first < end:
        if _around(token[first]):
            first += 1
        elif _around(token[end - 1]) or token[end - 1] in _SENTENCE_MARKS:
            end -= 1
        else:
            break
    return token[first:end]


def query_words(text: str) -> list[str]:
    """The words of the query that choose a place and a window, in its order, none twice in any
    case. A word is also looked for as it was written, where that is another text: its
    punctuation and symbols may carry its meaning (``C++``). Those alone are no word."""
    words: dict[str, str] = {}
    for token in text.split()[:MAX_QUERY_TOKENS]:
        if bare := _bare(token):
            for word in (bare, _written(token)):
                words.setdefault(word.lower(), word)
    return list(words.values())


def window(text: str, words: Sequence[str], also: int | None = None) -> str:
    """The snippet of ``text`` for ``words``, or its start when it holds none of them. ``also`` is
    one more start, taken only when its window shows more than every other."""
    held = [
        (len(word), found)
        for word in words
        if (found := [m.start() for m in re.finditer(re.escape(word), text, re.IGNORECASE)])
    ]
    if not held:
        return text[:SNIPPET_CHARS]
    # The candidates. The sets do the work: several words may stand at the same place.
    stands = set().union(*(found for _, found in held))
    anchored = {at - SNIPPET_LEAD for at in stands if at > SNIPPET_LEAD}
    if len(anchored) < len(stands):
        anchored.add(0)
    starts = sorted(anchored if also is None else anchored | {also})
    # Whole numbers in place of fractions: every weight times one common multiple of the counts.
    scale = math.lcm(*(len(found) for _, found in held))
    change = [0] * (len(starts) + 1)
    for length, found in held:
        worth = length**2 * (scale // len(found))
        # A window holds the occurrence at ``at`` whole if it starts from ``at - spare`` to ``at``.
        # Runs of these that meet are one, so that a window counts a word once.
        spare = SNIPPET_CHARS - length
        if spare < 0:
            continue
        low, high = found[0] - spare, found[0]
        for at in found:
            if at - spare > high:
                change[bisect_left(starts, low)] += worth
                change[bisect_right(starts, high)] -= worth
                low = at - spare
            high = at
        change[bisect_left(starts, low)] += worth
        change[bisect_right(starts, high)] -= worth
    shows = dict(zip(starts, accumulate(change[:-1]), strict=True))
    best = max(filter(anchored.__contains__, starts), key=shows.__getitem__)
    if also is not None and shows[also] > shows[best]:
        best = also
    return text[best : best + SNIPPET_CHARS]


def snippet(body: str, text: str) -> str:
    """The snippet of a chunk of pages or lines for the query ``text``."""
    # The window from the first place where any token of the text stands, punctuation and all, is
    # one more candidate: it may hold words that no window around a word holds together.
    tokens = text.split()[:MAX_QUERY_TOKENS]
    found = re.search("|".join(re.escape(token) for token in tokens), body, re.IGNORECASE)
    also = None if found is None else max(found.start() - SNIPPET_LEAD, 0)
    return window(body, query_words(text), also)
