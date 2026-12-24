"""Which part of a stored chunk a passage shows and cites (``docs/work/M08-21.md`` 3 to 5). Pure.

A chunk of pages or lines is cited as its range and its snippet is cut from the whole body. In any
other chunk a **place** is a run of consecutive elements with the same anchor: the passage shows
one place, its snippet is cut from the text of that place alone and it cites that anchor alone, so
a snippet that is not blank stands where it is cited. Which place is shown decides only how useful
the passage is, never who may see it.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from fractions import Fraction
from itertools import groupby, pairwise

from brain.extraction.anchor_calc import parse_anchor
from brain.extraction.anchors import Anchor, LineAnchor, PageAnchor
from brain.extraction.document_policy import is_blank
from brain.extraction.errors import InvalidAnchor
from brain.extraction.text_calc import JOIN
from brain.search.search_errors import IndexRejected
from brain.search.snippet_calc import MAX_QUERY_TOKENS, SNIPPET_CHARS, SNIPPET_LEAD, snippet


def parsed_anchors(texts: Sequence[str]) -> list[Anchor]:
    """The anchors of ``texts``; ``IndexRejected`` if one does not parse."""
    found: list[Anchor] = []
    try:
        found = [parse_anchor(text) for text in texts]
        unusable = False
    except InvalidAnchor:
        unusable = True
    if unusable:
        raise IndexRejected  # outside the handler: nothing of the anchor is chained
    return found


def _bare(word: str) -> str:
    """``word`` without the punctuation and symbols at its two ends."""
    first, end = 0, len(word)
    while first < end and unicodedata.category(word[first])[0] in "PS":
        first += 1
    while first < end and unicodedata.category(word[end - 1])[0] in "PS":
        end -= 1
    return word[first:end]


def query_words(text: str) -> list[str]:
    """The words of the query that choose a place, in its order, none twice in any case."""
    words: dict[str, str] = {}
    for token in text.split()[:MAX_QUERY_TOKENS]:
        if word := _bare(token):
            words.setdefault(word.lower(), word)
    return list(words.values())


def _fits(starts: list[object], anchors: int, length: int) -> list[int] | None:
    """``starts`` as offsets, if they can be those of a body of ``length`` with ``anchors``
    elements: one each, integers, from 0, rising, none past the end."""
    found = [start for start in starts if type(start) is int]
    if len(found) != len(starts) or len(found) != anchors or found[0] != 0:
        return None
    if any(after <= before for before, after in pairwise(found)):
        return None
    return found if found[-1] <= length else None


def places(anchors: Sequence[str], body: str, starts: list[int]) -> list[tuple[str, str]]:
    """``(anchor, text)`` of each place in order, the blank ones left out unless all are."""
    runs = [next(run) for _, run in groupby(range(len(anchors)), key=anchors.__getitem__)]
    ends = [max(starts[run] - len(JOIN), 0) for run in runs[1:]] + [len(body)]
    places = [(anchors[run], body[starts[run] : end]) for run, end in zip(runs, ends, strict=True)]
    return [place for place in places if not is_blank(place[1])] or places


def _chosen(places: list[tuple[str, str]], words: list[str]) -> tuple[str, str]:
    """The anchor and the snippet of the place that shows most of the query: each word counts its
    length squared divided by the number of places that hold it, and the first place wins a tie.
    The snippet is from the word that counts most there, else from the start of the place."""
    patterns = [re.compile(re.escape(word), re.IGNORECASE) for word in words]
    held = [
        {number: at.start() for number, one in enumerate(patterns) if (at := one.search(text))}
        for _, text in places
    ]
    holders = Counter(number for found in held for number in found)
    weights = {
        number: Fraction(len(words[number]) ** 2, count) for number, count in holders.items()
    }
    sums = [sum((weights[number] for number in found), Fraction()) for found in held]
    best = sums.index(max(sums))
    anchor, text = places[best]
    start = 0
    if found := held[best]:
        heaviest = max(sorted(found), key=weights.__getitem__)
        start = max(found[heaviest] - SNIPPET_LEAD, 0)
    return anchor, text[start : start + SNIPPET_CHARS]


def shown(
    anchors: tuple[str, ...], body: str, starts: object, text: str
) -> tuple[tuple[str, ...], str] | None:
    """The anchors and the snippet of the passage of one stored chunk for the query ``text``, or
    ``None`` when ``starts`` does not fit the chunk. An anchor that does not parse is
    ``IndexRejected``, whatever ``starts`` holds."""
    found = parsed_anchors(anchors)
    if type(starts) is not list:
        return None
    if not starts:
        ranged = any(all(type(one) is kind for one in found) for kind in (PageAnchor, LineAnchor))
        return (anchors, snippet(body, text)) if ranged else None
    offsets = _fits(starts, len(anchors), len(body))
    if offsets is None:
        return None
    anchor, cut = _chosen(places(anchors, body, offsets), query_words(text))
    return (anchor,), cut
