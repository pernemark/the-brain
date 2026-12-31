"""Which part of a stored chunk a passage shows and cites (``docs/work/M08-21.md`` 3 to 5). Pure.

A chunk of pages or lines is cited as its range and its snippet is cut from the whole body. In any
other chunk a **place** is a run of consecutive elements with the same anchor: the passage shows
one place, its snippet is cut from the text of that place alone and it cites that anchor alone, so
a snippet that is not blank stands where it is cited. Which place is shown decides only how useful
the passage is, never who may see it.
"""

from __future__ import annotations

import re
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
from brain.search.snippet_calc import query_words, snippet, window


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
    The snippet is the window of that place's text alone (``snippet_calc.window``)."""
    patterns = [re.compile(re.escape(word), re.IGNORECASE) for word in words]
    held = [
        {number for number, one in enumerate(patterns) if one.search(text)} for _, text in places
    ]
    holders = Counter(number for found in held for number in found)
    weights = {
        number: Fraction(len(words[number]) ** 2, count) for number, count in holders.items()
    }
    sums = [sum((weights[number] for number in found), Fraction()) for found in held]
    anchor, text = places[sums.index(max(sums))]
    return anchor, window(text, words)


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
