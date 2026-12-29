"""Reading OpenSearch's answers to a document query (``docs/work/M08-4.md`` 2, 5, 6). Pure.

Totals are never read. A score is read from the ``sort`` values of a candidate to tell equal
scores apart from others, and is kept in :class:`Candidate` alone. A malformed candidate is dropped
silently, as a hit that cannot be verified is; an answer of the wrong shape, a well-formed candidate
without its score included, is an error with fixed text.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any
from uuid import UUID

from brain.extraction.anchor_calc import MAX_ANCHOR_TEXT
from brain.permissions.index_terms_policy import TERMS_VERSION
from brain.search.chunks_calc import MAX_ANCHORS, MAX_CHUNKS
from brain.search.document_query_policy import CANDIDATE_FIELDS
from brain.search.index_mapping_policy import MAPPING_VERSION, is_current_index
from brain.search.search_errors import IndexRejected, IndexStale, IndexUnavailable


@dataclass(frozen=True, slots=True, repr=False)
class Candidate:
    """What the index claims about one matching document. Nothing of it is used unverified."""

    asset_id: UUID
    revision_id: UUID
    chunk: int
    score: float = field(default=0.0, compare=False)
    """Of one request: comparable within its list only."""


@dataclass(frozen=True, slots=True, repr=False)
class Stored:
    """The text of one chunk of a verified hit."""

    anchors: tuple[str, ...]
    body: str
    starts: object
    """As stored, unchecked: ``place_calc`` judges it after the anchors have parsed."""


def current_index(alias: str, found: Mapping[str, object]) -> tuple[str, str | None]:
    """The one physical index behind ``alias`` and the space of its vectors; ``IndexStale`` for
    anything but one index of this mapping whose name is a generation of its own ``_meta``."""
    if len(found) != 1:
        raise IndexStale
    ((name, meta),) = found.items()
    if type(meta) is not dict or "space_key" not in meta:
        raise IndexStale
    for key, version in (("mapping_version", MAPPING_VERSION), ("terms_version", TERMS_VERSION)):
        if type(meta.get(key)) is not int or meta[key] != version:
            raise IndexStale
    space_key = meta["space_key"]
    if space_key is not None and type(space_key) is not str:
        raise IndexStale
    if not is_current_index(alias, space_key, name):
        raise IndexStale
    return name, space_key


def _uuid(value: object) -> UUID | None:
    """A UUID from its canonical lower-case text only."""
    if type(value) is not str or len(value) != 36:
        return None
    try:
        found = UUID(value)
    except ValueError:
        return None
    return found if str(found) == value else None


def _candidate(entry: object) -> Candidate | None:
    source = entry.get("_source") if type(entry) is dict else None
    if type(source) is not dict or set(source) != set(CANDIDATE_FIELDS):
        return None
    asset_id, revision_id = _uuid(source["asset_id"]), _uuid(source["revision_id"])
    chunk = source["chunk"]
    if asset_id is None or revision_id is None:
        return None
    if type(chunk) is not int or not 0 <= chunk < MAX_CHUNKS:
        return None
    return Candidate(asset_id, revision_id, chunk)


def _scored(entry: Mapping[str, object], found: Candidate) -> Candidate:
    """``found`` with its score, the first of the three ``sort`` values of the request."""
    values = entry.get("sort")
    if type(values) is not list or len(values) != 3:
        raise IndexRejected
    score = values[0]
    if type(score) is not float or not math.isfinite(score):
        raise IndexRejected
    return replace(found, score=score)


def _check_complete(answer: Mapping[str, Any]) -> None:
    timed_out, shards = answer.get("timed_out"), answer.get("_shards")
    failed = shards.get("failed") if type(shards) is dict else None
    if type(timed_out) is not bool or type(failed) is not int:
        raise IndexRejected
    if timed_out or failed != 0:
        raise IndexUnavailable


def candidates(answer: Mapping[str, Any], budget: int) -> list[Candidate]:
    """The well-formed candidates in rank order. A partial answer is ``IndexUnavailable``."""
    _check_complete(answer)
    hits = answer.get("hits")
    entries = hits.get("hits") if type(hits) is dict else None
    if type(entries) is not list or len(entries) > budget:
        raise IndexRejected
    return [_scored(entry, found) for entry in entries if (found := _candidate(entry)) is not None]


def _stored(doc: object, wanted: Candidate) -> Stored | None:
    if type(doc) is dict and "error" in doc:
        # A closed or deleted index answers 200 with these: not "not there".
        raise IndexUnavailable
    source = doc.get("_source") if type(doc) is dict and doc.get("found") is True else None
    if type(source) is not dict or type(source.get("chunk")) is not int:
        return None
    if (source.get("asset_id"), source.get("revision_id"), source["chunk"]) != (
        str(wanted.asset_id),
        str(wanted.revision_id),
        wanted.chunk,
    ):
        return None
    anchors, body = source.get("anchors"), source.get("body")
    if type(body) is not str or type(anchors) is not list or len(anchors) > MAX_ANCHORS:
        return None
    if any(type(anchor) is not str or len(anchor) > MAX_ANCHOR_TEXT for anchor in anchors):
        return None
    return Stored(tuple(anchors), body, source.get("starts"))


def stored(answer: Mapping[str, Any], wanted: Sequence[Candidate]) -> list[Stored | None]:
    """The text of each wanted chunk, in order; ``None`` where the document is not there or is no
    longer of the verified revision. An entry that holds an error is ``IndexUnavailable``."""
    docs = answer.get("docs")
    if type(docs) is not list or len(docs) != len(wanted):
        raise IndexRejected
    return [_stored(doc, want) for doc, want in zip(docs, wanted, strict=True)]
