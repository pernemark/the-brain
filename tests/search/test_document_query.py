"""The request bodies, the index check and the answer parsing (M08-4 criteria 1, 2, 3, 10). Pure."""

from __future__ import annotations

import copy
import json
from typing import Any
from uuid import UUID

import pytest

from brain.extraction.anchor_calc import MAX_ANCHOR_TEXT
from brain.permissions.hit_verification import MAX_HITS
from brain.permissions.index_terms_policy import QueryFilter
from brain.search import document_query_policy as policy
from brain.search import index_mapping_policy as mapping
from brain.search import search_answer_calc as answers
from brain.search.search_answer_calc import Candidate, Stored
from brain.search.search_errors import IndexRejected, IndexStale, IndexUnavailable
from tests.search.query_support import ANY, GENERATION, candidate, found, generation

A = UUID("00000000-0000-4000-8000-00000000000a")
B = UUID("00000000-0000-4000-8000-00000000000b")
R = UUID("00000000-0000-4000-8000-0000000000f1")
QUERY = QueryFilter(1, ("p1:aa", "p1:bb"), (str(A), str(B)), 1_700_000_000_000)

FILTER = (
    '[{"term":{"perm_version":1}},{"terms":{"perm_terms":["p1:aa","p1:bb"]}},'
    f'{{"terms":{{"perm_source":["{A}","{B}"]}}}},'
    '{"range":{"perm_fresh_until":{"gt":1700000000000}}}]'
)
TAIL = (
    ',"size":200,"sort":[{"_score":"desc"},{"asset_id":"asc"},{"chunk":"asc"}],'
    '"track_total_hits":false}'
)
HEAD = '{"_source":{"includes":["asset_id","chunk","revision_id"]},"query":'
KEYWORD = (
    HEAD + '{"bool":{"filter":' + FILTER + ',"minimum_should_match":1,"should":['
    '{"bool":{"filter":[{"term":{"chunk":0}}],"must":[{"multi_match":{"fields":'
    '["title^3","title.exact^3","path^2","path.exact^2"],"query":"TEXT","type":"best_fields"}}]}},'
    '{"multi_match":{"fields":["headings^2","headings.exact^2","body","body.exact"],'
    '"query":"TEXT","type":"best_fields"}}]}}' + TAIL
)
VECTOR = (
    HEAD
    + '{"knn":{"vector":{"filter":{"bool":{"filter":'
    + FILTER
    + '}},"k":200,"vector":[0.6,-0.8]}}}'
    + TAIL
)
_FIELDS = '"_source":["anchors","asset_id","body","chunk","revision_id","starts"]'
MGET = f'{{"docs":[{{"_id":"{A}:0",{_FIELDS}}},{{"_id":"{B}:12",{_FIELDS}}}]}}'
FORBIDDEN = {
    *("aggs", "aggregations", "suggest", "highlight", "explain", "profile", "post_filter"),
    *("timeout", "terminate_after", "track_scores", "min_score", "script_fields", "collapse"),
    *("docvalue_fields", "stored_fields", "rescore", "query_string", "simple_query_string"),
    *("regexp", "wildcard", "fuzzy", "fuzziness"),
}


def _keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value).union(*map(_keys, value.values()))
    return set().union(*map(_keys, value)) if isinstance(value, list) else set()


def test_the_bodies_are_exact() -> None:
    assert policy.keyword_body(QUERY, "TEXT").decode() == KEYWORD
    assert policy.vector_body(QUERY, (0.6, -0.8)).decode() == VECTOR
    assert policy.mget_body([(A, 0), (B, 12)]).decode() == MGET
    assert 2 * policy.CANDIDATE_BUDGET <= MAX_HITS
    for body in (KEYWORD, VECTOR, MGET):
        assert not _keys(json.loads(body)) & FORBIDDEN


@pytest.mark.parametrize(
    "text", ['a* b? c~2 "d" (e) AND field:value /re/', "é ü 漢字", "{}\\ -x +y OR NOT"]
)
def test_the_text_is_only_a_match_string(text: str) -> None:
    written = json.dumps(text, ensure_ascii=False)
    assert policy.keyword_body(QUERY, text).decode() == KEYWORD.replace('"TEXT"', written)


@pytest.mark.parametrize(
    "text",
    ["", "   ", "x" * 513, "a\x00", "a\nb", "a\x7f", "a\x85b", "a\ud800", "\u3000", None, 5, b"a"],
)
def test_refused_texts(text: object) -> None:
    assert not policy.accepts(text)


def test_accepted_texts() -> None:
    class Text(str):
        pass

    assert all(policy.accepts(text) for text in ("x", "x" * 512, " a ", "é 漢字 😀"))
    assert not policy.accepts(Text("a"))


# --- the index ----------------------------------------------------------------------------------


@pytest.mark.parametrize("space", [None, ANY])
def test_a_generation_of_its_own_meta_is_current(space: Any) -> None:
    name = generation("docs", space)
    meta = mapping.index_meta(space)
    assert answers.current_index("docs", {name: meta}) == (name, meta["space_key"])


def _meta(**changed: Any) -> dict[str, Any]:
    return {**mapping.index_meta(None), **changed}


NAME = generation("docs")
STALE: dict[str, dict[str, Any]] = {
    "none": {},
    "two": {NAME: _meta(), NAME[:-1] + "4": _meta()},
    "named-like-the-alias": {"docs": _meta()},
    "no-generation": {"docs-m2-kw": _meta()},
    "another-alias": {generation("doc"): _meta()},
    "alias-is-a-pattern": {generation("dXcs"): _meta()},
    "stamp-13": {"docs-m2-kw-g2026122213595a1b2c3": _meta()},
    "upper-case-token": {"docs-m2-kw-g20261222135959A1B2C3": _meta()},
    "trailing": {NAME + "\n": _meta()},
    "non-ascii-digit": {NAME.replace("g2", "g\u0662"): _meta()},
    "no-meta": {NAME: None},
    "meta-list": {NAME: []},
    "mapping-version": {"docs-m1-kw" + GENERATION: _meta(mapping_version=1)},
    "mapping-version-in-meta": {NAME: _meta(mapping_version=1)},
    "mapping-version-true": {NAME: _meta(mapping_version=True)},
    "terms-version": {NAME: _meta(terms_version=2)},
    "terms-version-true": {NAME: _meta(terms_version=True)},
    "no-terms-version": {NAME: {"mapping_version": 2, "space_key": None}},
    "no-space-key": {NAME: {"mapping_version": 2, "terms_version": 1}},
    "space-true": {NAME: _meta(space_key=True)},
    "space-true-in-name": {"docs-m2-True" + GENERATION: _meta(space_key=True)},
    "another-space": {NAME: _meta(space_key=ANY.key)},
    "keyword-in-meta": {generation("docs", ANY): _meta()},
}


@pytest.mark.parametrize("case", STALE.values(), ids=STALE.keys())
def test_any_other_index_is_stale(case: dict[str, Any]) -> None:
    alias = "d.cs" if case == STALE["alias-is-a-pattern"] else "docs"
    with pytest.raises(IndexStale):
        answers.current_index(alias, case)


# --- candidates ---------------------------------------------------------------------------------


def _changed(key: str, value: Any) -> dict[str, Any]:
    entry = candidate(A, R)
    entry["_source"][key] = value
    return entry


def _without(key: str) -> dict[str, Any]:
    entry = candidate(A, R)
    del entry["_source"][key]
    return entry


MALFORMED: list[Any] = [
    None,
    [],
    {},
    {"_source": None},
    *(_without(key) for key in ("asset_id", "chunk", "revision_id")),
    _changed("body", "x"),
    _changed("asset_id", str(A).upper()),
    _changed("asset_id", A.hex),
    _changed("asset_id", f"{{{A.hex}}}  "),
    _changed("revision_id", "x" * 36),
    _changed("revision_id", 7),
    *(_changed("chunk", value) for value in (True, -1, 10_000, 1.0, "1", None)),
]


@pytest.mark.parametrize("entry", MALFORMED, ids=range(len(MALFORMED)))
def test_a_malformed_candidate_is_dropped_alone(entry: Any) -> None:
    answer = found([candidate(A, R, 9_999), entry, candidate(B, R)])
    assert answers.candidates(answer, 3) == [Candidate(A, R, 9_999), Candidate(B, R, 0)]


@pytest.mark.parametrize(
    ("path", "value", "error"),
    [
        (("timed_out",), True, IndexUnavailable),
        (("_shards", "failed"), 1, IndexUnavailable),
        (("timed_out",), None, IndexRejected),
        (("timed_out",), 0, IndexRejected),
        (("_shards",), None, IndexRejected),
        (("_shards", "failed"), False, IndexRejected),
        (("hits",), [], IndexRejected),
        (("hits", "hits"), {}, IndexRejected),
        (("hits", "hits"), [candidate(A, R)] * 3, IndexRejected),
    ],
)
def test_a_partial_or_wrong_answer_is_an_error(
    path: tuple[str, ...], value: Any, error: type[Exception]
) -> None:
    answer = found([candidate(A, R)])
    target = answer
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(error):
        answers.candidates(answer, 2)


def test_a_candidate_has_the_score_of_its_sort_values() -> None:
    answer = found([candidate(A, R), candidate(B, R)])
    assert [one.score for one in answers.candidates(answer, 2)] == [2.0, 1.0]


NO_SCORES: list[Any] = [
    None,
    {},
    [],
    [1.0],
    [1.0, str(A), 0, 0],
    [None, str(A), 0],
    ["1.0", str(A), 0],
    [1, str(A), 0],
    [True, str(A), 0],
    [float("nan"), str(A), 0],
    [float("inf"), str(A), 0],
]


@pytest.mark.parametrize("values", NO_SCORES, ids=range(len(NO_SCORES)))
def test_a_candidate_without_its_score_refuses_the_answer(values: Any) -> None:
    answer = found([candidate(A, R), {**candidate(B, R), "sort": values}])
    with pytest.raises(IndexRejected) as raised:
        answers.candidates(answer, 2)
    assert raised.value.args == (IndexRejected.text,)


def test_a_candidate_without_sort_values_refuses_the_answer() -> None:
    answer = found([candidate(A, R)])
    del answer["hits"]["hits"][0]["sort"]
    with pytest.raises(IndexRejected):
        answers.candidates(answer, 2)


# --- the multi-get ------------------------------------------------------------------------------

DOC: dict[str, Any] = {
    "found": True,
    "_source": {
        "anchors": ["lines=1", "a" * MAX_ANCHOR_TEXT],
        "asset_id": str(A),
        "body": "text",
        "chunk": 1,
        "revision_id": str(R),
        "starts": [],
    },
}


def _doc(**changed: Any) -> dict[str, Any]:
    doc = copy.deepcopy(DOC)
    doc["_source"].update(changed)
    return doc


@pytest.mark.parametrize(
    "doc",
    [
        None,
        {"found": False},
        {**DOC, "found": 1},
        {"found": True},
        _doc(asset_id=str(B)),
        _doc(revision_id=str(B)),
        _doc(chunk=2),
        _doc(chunk=True),
        _doc(anchors="lines=1"),
        _doc(anchors=["lines=1", 2]),
        _doc(anchors=["lines=1"] * 257),
        _doc(anchors=["a" * (MAX_ANCHOR_TEXT + 1)]),
        _doc(body=None),
    ],
)
def test_an_unusable_document_gives_no_text(doc: Any) -> None:
    wanted = [Candidate(A, R, 1), Candidate(A, R, 1)]
    kept = Stored(("lines=1", "a" * MAX_ANCHOR_TEXT), "text", [])
    assert answers.stored({"docs": [doc, DOC]}, wanted) == [None, kept]


@pytest.mark.parametrize("docs", [None, {}, [], [DOC, DOC]])
def test_a_multi_get_of_the_wrong_length_is_rejected(docs: Any) -> None:
    with pytest.raises(IndexRejected):
        answers.stored({"docs": docs}, [Candidate(A, R, 1)])


@pytest.mark.parametrize(
    "entry",
    [
        {"_id": "a:1", "error": {"type": "index_closed_exception", "reason": "canary"}},
        {"error": None},
        {**DOC, "error": {}},
    ],
)
def test_a_multi_get_entry_with_an_error_is_unavailable(entry: Any) -> None:
    """A closed or deleted index answers 200 with such entries: it is not "not there"."""
    wanted = [Candidate(A, R, 1), Candidate(A, R, 1)]
    with pytest.raises(IndexUnavailable) as caught:
        answers.stored({"docs": [DOC, entry]}, wanted)
    assert str(caught.value) == IndexUnavailable.text
