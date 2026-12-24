"""What a document query accepts and the bodies it sends (``docs/work/M08-4.md`` 3, 4, 6). Pure.

The same arguments give byte-identical bodies: sorted keys, fixed separators. The caller's text is
only ever the ``query`` string of a ``multi_match``, never query syntax. The node refuses a query of
more than 1 024 clauses, so the keyword request takes :func:`keyword_text`, a start of the text that
is within the bound (``docs/work/M08-6.md`` 13). The permission filter
(``docs/work/M08-2.md`` rule 7) is in both requests, inside the ``knn`` clause in the vector one,
so it applies before the nearest neighbours are chosen. The candidate requests name three fields
and no content: text is asked for by :func:`mget_body` alone, for verified hits.
"""

from __future__ import annotations

import json
import re
import unicodedata
from bisect import bisect_right
from collections.abc import Iterable, Sequence
from typing import Any, Final
from uuid import UUID

from brain.permissions import index_terms_policy as terms
from brain.search.bulk_calc import doc_id

MAX_QUERY_CHARS: Final = 512
# Candidates of one request, the same for every caller. Two requests fit one ``verify_hits`` call.
CANDIDATE_BUDGET = 200
CANDIDATE_FIELDS: Final = ("asset_id", "chunk", "revision_id")
PASSAGE_FIELDS: Final = ("anchors", "asset_id", "body", "chunk", "revision_id", "starts")
# Boosts change the order only (M11-4 tunes them).
TITLE_BOOST: Final = 3
PATH_BOOST: Final = 2
HEADINGS_BOOST: Final = 2
_NAME_FIELDS: Final = (
    f"title^{TITLE_BOOST}",
    f"title.exact^{TITLE_BOOST}",
    f"path^{PATH_BOOST}",
    f"path.exact^{PATH_BOOST}",
)
_TEXT_FIELDS: Final = (
    f"headings^{HEADINGS_BOOST}",
    f"headings.exact^{HEADINGS_BOOST}",
    "body",
    "body.exact",
)


def accepts(text: object) -> bool:
    """Whether ``text`` is searched: exactly a ``str`` of 1 to :data:`MAX_QUERY_CHARS` characters,
    not blank, without control characters or lone surrogates."""
    if type(text) is not str or not 1 <= len(text) <= MAX_QUERY_CHARS or not text.strip():
        return False
    return all(unicodedata.category(char) not in ("Cc", "Cs") for char in text)


# A query has one clause for each term of each field, and the text goes to four fields with the
# ``standard`` analyzer and to four that split at white space only. 255 terms of both kinds leave
# room for the filter clauses: 127 words or 254 ideographs, as the node was measured.
MAX_QUERY_TERMS: Final = 255
# Lucene cuts a token at 255 UTF-16 units.
_MAX_TOKEN_UNITS: Final = 254
# The letters and digits that the ``standard`` analyzer keeps together, by kind. Every other
# character that is not a separator is counted as a term of its own.
_RUNS: Final = (
    (0x0000, 0x0DFF, "word"),
    (0x0E00, 0x0EFF, "southeast asian"),
    (0x1000, 0x109F, "southeast asian"),
    (0x1100, 0x11FF, "hangul"),
    (0x1780, 0x17FF, "southeast asian"),
    (0x1E00, 0x1FFF, "word"),
    (0x30A0, 0x30FF, "katakana"),
    (0x3130, 0x318F, "hangul"),
    (0x31F0, 0x31FF, "katakana"),
    (0xAC00, 0xD7A3, "hangul"),
    (0xFF10, 0xFF5A, "word"),
    (0xFF66, 0xFF9F, "katakana"),
)
_INVISIBLE: Final = frozenset("\u00ad\u200b\u200c\u200d\u200e\u200f\u2060\ufeff")
# Punctuation that the analyzer keeps: as an emoji, or as a letter or a digit.
# Among them the punctuation of Tai Tham and Tai Viet, which it reads as letters.
_WORD_PUNCTUATION: Final = frozenset(
    "\u203c\u2049\u3030\u303d\u30a0\u055b\u055c\u055e\u05f3\u066b\uaade\uaadf"
).union(map(chr, range(0x1AA0, 0x1AAE)))
# The node's ``whitespace`` tokenizer does not split at the three no-break spaces.
_WORDS: Final = re.compile(r"(?:\S|[\u00a0\u2007\u202f])+")


def _kind(char: str) -> str:
    """``""`` for a separator, ``"mark"``, ``"single"``, or the kind of run ``char`` is part of."""
    category = unicodedata.category(char)
    if char.isspace() or category[0] == "Z" or char in _INVISIBLE:
        return ""
    # A letter or mark newer than the node's Unicode tables splits a run there.
    known = unicodedata.ucd_3_2_0.category(char) != "Cn"
    if category[0] == "M":
        return "mark" if known else "single"
    if category == "Pc":
        return "word"
    if category[0] == "P":
        return "single" if char in _WORD_PUNCTUATION else ""
    if known and (category[0] == "L" or category == "Nd"):
        code = ord(char)
        return next((kind for first, last, kind in _RUNS if first <= code <= last), "single")
    return "" if char.isascii() else "single"


def _units(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _terms(text: str) -> int:
    """At least the terms the node makes of ``text`` with both analyzers together."""
    words = sum((_units(word) - 1) // _MAX_TOKEN_UNITS + 1 for word in _WORDS.findall(text))
    count, run, length = 0, "", 0
    for char in text:
        kind = _kind(char)
        if kind == "mark":
            count += not run  # a mark stays with the run before it
            length += bool(run)
        elif kind in ("", "single"):
            count += kind == "single"
            run = ""
        else:
            length = length + _units(char) if kind == run else _units(char)
            if kind != run or length > _MAX_TOKEN_UNITS:
                count, run, length = count + 1, kind, _units(char)
    return words + count


def keyword_text(text: str) -> str:
    """``text``, or when it has too many terms for one query its longest start that has not, cut
    between words, or between characters inside a word that is too long by itself."""
    if _terms(text) <= MAX_QUERY_TERMS:
        return text
    end = 0
    for word in _WORDS.finditer(text):
        if _terms(text[: word.end()]) > MAX_QUERY_TERMS:
            if end and _terms(word.group()) <= MAX_QUERY_TERMS:
                return text[:end]
            break
        end = word.end()
    cut = bisect_right(range(len(text) + 1), MAX_QUERY_TERMS, key=lambda n: _terms(text[:n]))
    return text[: cut - 1]


def _encoded(body: dict[str, Any]) -> bytes:
    text = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return text.encode("utf-8")


def filter_clauses(query: terms.QueryFilter) -> list[dict[str, Any]]:
    """The four clauses of ``index_terms_policy.matches`` in the index's query language."""
    return [
        {"term": {terms.FIELD_VERSION: query.version}},
        {"terms": {terms.FIELD_TERMS: list(query.terms)}},
        {"terms": {terms.FIELD_SOURCE: list(query.sources)}},
        {"range": {terms.FIELD_FRESH_UNTIL: {"gt": query.fresh_after_ms}}},
    ]


def _candidates(query: dict[str, Any]) -> bytes:
    return _encoded(
        {
            "_source": {"includes": list(CANDIDATE_FIELDS)},
            "query": query,
            "size": CANDIDATE_BUDGET,
            "sort": [{"_score": "desc"}, {"asset_id": "asc"}, {"chunk": "asc"}],
            "track_total_hits": False,
        }
    )


def _multi_match(text: str, fields: Sequence[str]) -> dict[str, Any]:
    return {"multi_match": {"fields": list(fields), "query": text, "type": "best_fields"}}


def keyword_body(query: terms.QueryFilter, text: str) -> bytes:
    """Title and path are in every chunk; they match on chunk 0 alone, so one large document does
    not fill the budget with its chunks."""
    text = keyword_text(text)
    names = {
        "bool": {
            "filter": [{"term": {"chunk": 0}}],
            "must": [_multi_match(text, _NAME_FIELDS)],
        }
    }
    return _candidates(
        {
            "bool": {
                "filter": filter_clauses(query),
                "minimum_should_match": 1,
                "should": [names, _multi_match(text, _TEXT_FIELDS)],
            }
        }
    )


def vector_body(query: terms.QueryFilter, vector: Sequence[float]) -> bytes:
    nearest = {
        "filter": {"bool": {"filter": filter_clauses(query)}},
        "k": CANDIDATE_BUDGET,
        "vector": list(vector),
    }
    return _candidates({"knn": {"vector": nearest}})


def mget_body(passages: Iterable[tuple[UUID, int]]) -> bytes:
    """The documents of ``(asset, chunk)`` pairs, in that order."""
    fields = list(PASSAGE_FIELDS)
    docs = [{"_id": doc_id(asset, chunk), "_source": fields} for asset, chunk in passages]
    return _encoded({"docs": docs})
