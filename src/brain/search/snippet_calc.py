"""The snippet of a passage (``docs/work/M12-122.md``, ``docs/work/M08-4.md`` 6). Pure: no I/O.

It is the window of the text that shows most of the query. A window begins a little before an
occurrence of a word of the query; each word that it holds whole counts its length squared divided
by the number of its occurrences in the text, once a window; the first window wins a tie. A word
that has no room after it counts half (``docs/work/M12-126.md``): what answers a query often
follows its words. Room is ``SNIPPET_ROOM`` characters of the window after the word, or the end of
the text, whichever comes first.

No cap on the occurrences: each is looked at twice, and there are at most ``len(text) / len(word)``
of a word, so the work grows with the text and the words, not with their product by the windows.
Positions are those of the text itself: it is never case-folded, which could change its length.
"""

from __future__ import annotations

import math
import re
import unicodedata
from bisect import bisect_left, bisect_right
from collections.abc import Iterator, Sequence
from itertools import accumulate, chain, compress, count
from operator import sub
from typing import Final

SNIPPET_CHARS: Final = 300
SNIPPET_LEAD: Final = 100
SNIPPET_ROOM: Final = 60
MAX_QUERY_TOKENS: Final = 32


def _bare(word: str) -> str:
    """``word`` without the punctuation and symbols at its two ends."""
    first, end = 0, len(word)
    while first < end and unicodedata.category(word[first])[0] in "PS":
        first += 1
    while first < end and unicodedata.category(word[end - 1])[0] in "PS":
        end -= 1
    return word[first:end]


def query_words(text: str) -> list[str]:
    """The words of the query that choose a place and a window, in its order, none twice in any
    case. A word is also looked for as it was written, where that is another text: the punctuation
    and symbols at its ends may carry its meaning (``C++``). Those alone are no word."""
    words: dict[str, str] = {}
    for token in text.split()[:MAX_QUERY_TOKENS]:
        if bare := _bare(token):
            for word in (bare, token):
                words.setdefault(word.lower(), word)
    return list(words.values())


def _runs(found: Sequence[int], spare: int) -> Iterator[tuple[int, int]]:
    """The first and last start of each run of the window starts from ``at - spare`` to ``at``, for
    every ``at`` of ``found``, which rises. Runs that meet are one: a window counts a word once."""
    if spare < 0:
        return
    # The places in ``found`` that stand too far from the one before to share a window.
    cuts = list(compress(count(1), map(spare.__lt__, map(sub, found[1:], found))))
    for first, after in zip((0, *cuts), (*cuts, len(found)), strict=True):
        yield found[first] - spare, found[after - 1]


def _with_room(found: Sequence[int], spare: int, tail: int) -> Iterator[tuple[int, int]]:
    """``_runs`` of the starts whose window holds an occurrence with room after it. From ``tail``
    on a window reaches the end of the text, which is room enough."""
    for low, high in _runs(found, spare - SNIPPET_ROOM):
        yield low, min(high, tail - 1)
    yield tail, found[-1]


def window(text: str, words: Sequence[str]) -> str:
    """The snippet of ``text`` for ``words``, or its start when it holds none of them."""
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
    starts = sorted(anchored)
    # Whole numbers in place of fractions: every weight times one common multiple of the counts.
    scale = math.lcm(*(len(found) for _, found in held))
    change = [0] * (len(starts) + 1)
    for length, found in held:
        # Half a weight for a window that holds the word, the other half for one with room.
        half = length**2 * (scale // len(found))
        spare = SNIPPET_CHARS - length
        roomy = _with_room(found, spare, len(text) - SNIPPET_CHARS)
        for low, high in chain(_runs(found, spare), roomy):
            if low <= high:
                change[bisect_left(starts, low)] += half
                change[bisect_right(starts, high)] -= half
    shows = list(accumulate(change[:-1]))
    best = starts[shows.index(max(shows))]
    return text[best : best + SNIPPET_CHARS]


def snippet(body: str, text: str) -> str:
    """The snippet of a chunk of pages or lines for the query ``text``."""
    return window(body, query_words(text))
