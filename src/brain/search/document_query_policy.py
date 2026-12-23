"""What a document query accepts and the bodies it sends (``docs/work/M08-4.md`` 3, 4, 6). Pure.

The same arguments give byte-identical bodies: sorted keys, fixed separators. The caller's text is
only ever the ``query`` string of a ``multi_match``, never query syntax. The permission filter
(``docs/work/M08-2.md`` rule 7) is in both requests, inside the ``knn`` clause in the vector one,
so it applies before the nearest neighbours are chosen. The candidate requests name three fields
and no content: text is asked for by :func:`mget_body` alone, for verified hits.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Iterable, Sequence
from typing import Any, Final
from uuid import UUID

from brain.permissions import index_terms_policy as terms
from brain.search.bulk_calc import doc_id

MAX_QUERY_CHARS: Final = 512
# Candidates of one request, the same for every caller. Two requests fit one ``verify_hits`` call.
CANDIDATE_BUDGET = 200
CANDIDATE_FIELDS: Final = ("asset_id", "chunk", "revision_id")
PASSAGE_FIELDS: Final = ("anchors", "asset_id", "body", "chunk", "revision_id")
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
