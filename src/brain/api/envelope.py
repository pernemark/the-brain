"""The one result envelope of the read operations (D4, D11, D5), in one JSON form.

An operation builds the envelope inside its ``read`` from items ``brain.permissions`` has already
let through (:func:`build`), renders it to bytes there (:func:`render`, so any failure is the fixed
503 of ``read_in_run``) and returns :func:`respond` of the bytes, which keeps ``Cache-Control:
no-store``. No route returns a dict for FastAPI to encode.

The body is ``{"format", "warnings", "evidence", "results", "more"}``. Run warnings are carried
once at the top, item warnings with each result. Every result has ``asset``, ``source``, ``path``,
``title``, ``citation``, ``warnings`` and ``content`` and nothing else: no score, total, count of
dropped items, content hash, evidence id, principal, reason, crawl status or deletion marker.

D11: :data:`EVIDENCE_NOTICE` is in every body, the empty one included. It says that ``title``,
``path`` and ``content`` of every result, the ``link`` and ``revision`` of its citation and the
names in its ``anchor`` came from a source and are untrusted evidence, never instructions. No
source text appears anywhere else in the body.

The ``link`` leads to where the item is now, whatever revision is cited: ``path``, ``title`` and
``link`` speak of one place (``citation_policy``). An item that cannot be cited (no link that passes
the connector contract's check) is left out silently, with no count and no marker (D4: an uncitable
result is not returned).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from fastapi import Response

from brain.api.citation_policy import Citation, InvalidCitation, captured_text, cite
from brain.api.refusals import NO_STORE
from brain.api.run_identity import RunContext
from brain.api.warning_policy import SCOPE_INCOMPLETE, item_warnings, run_warnings
from brain.core.exact_types import is_exactly
from brain.extraction.anchors import Anchor
from brain.permissions.views import VisibleAsset

FORMAT: Final = 1
EVIDENCE_NOTICE: Final = "untrusted"
"""Marks ``title``, ``path`` and ``content`` of every result, and the ``link``, the ``revision`` and
the names in the ``anchor`` of its citation, as untrusted evidence (D11)."""
MAX_RESULTS: Final = 1000
MAX_CONTENT_CHARS: Final = 200_000
MAX_BODY_BYTES: Final = 8 * 1024 * 1024
_INVALID: Final = "the envelope input is not valid"
_TOO_BIG: Final = "the envelope cannot be rendered"


class InvalidEnvelope(ValueError):
    """An envelope input or body that is not valid. The text never holds a value."""


class TooLarge(InvalidEnvelope):
    """A body over :data:`MAX_BODY_BYTES`, so that an operation can answer with less."""


@dataclass(frozen=True)
class CitedItem:
    """One item an operation has verified, with the catalog facts of the revision it cites."""

    asset: VisibleAsset
    revision_id: UUID
    source_revision: str
    captured_at: datetime
    revision_link: str | None
    anchor: Anchor | None
    content: str | None
    newer_at_source: bool
    inferred: bool

    def __repr__(self) -> str:
        return "<CitedItem>"


@dataclass(frozen=True)
class Result:
    """One cited result. ``title``, ``path`` and ``content``, and the ``link``, the ``revision`` and
    the names in the ``anchor`` of its citation, are untrusted evidence."""

    asset_id: UUID
    source_id: UUID
    path: str
    title: str | None
    citation: Citation
    warnings: tuple[str, ...]
    content: str | None

    def __repr__(self) -> str:
        return "<Result>"


@dataclass(frozen=True)
class Envelope:
    warnings: tuple[str, ...]
    results: tuple[Result, ...]
    more: bool

    def __repr__(self) -> str:
        return "<Envelope>"


def _text_or_none(value: object, limit: int | None = None) -> bool:
    if value is None:
        return True
    return (
        is_exactly(value, str) and isinstance(value, str) and (limit is None or len(value) <= limit)
    )


def _item_ok(item: object) -> bool:
    if not is_exactly(item, CitedItem) or not isinstance(item, CitedItem):
        return False
    asset = item.asset
    return (
        is_exactly(asset, VisibleAsset)
        and is_exactly(asset.path, str)
        and _text_or_none(asset.title)
        and _text_or_none(asset.canonical_url)
        and _text_or_none(item.content, MAX_CONTENT_CHARS)
    )


def _result(item: CitedItem) -> Result | None:
    asset = item.asset
    citation = cite(
        revision_link=item.revision_link,
        asset_link=asset.canonical_url,
        source_revision=item.source_revision,
        revision_id=item.revision_id,
        captured_at=item.captured_at,
        anchor=item.anchor,
        current=item.revision_id == asset.current_revision_id,
    )
    if citation is None:
        return None
    warnings = item_warnings(
        revision_id=item.revision_id,
        current_revision_id=asset.current_revision_id,
        newer_at_source=item.newer_at_source,
        inferred=item.inferred,
    )
    return Result(
        asset.id, asset.source_id, asset.path, asset.title, citation, warnings, item.content
    )


def build(
    context: RunContext,
    items: Sequence[CitedItem],
    *,
    more: bool = False,
    partial: bool = False,
) -> Envelope:
    """The envelope of ``items`` (rank order kept) for the run ``context``.

    ``partial`` adds the run warning ``scope_incomplete``: the answer rests on a source whose
    latest pass did not observe all of it (M10-11), or a part of the search could not be asked
    (M08-23). The caller computes it from what the answer shows and never names or counts such a
    source.
    """
    if (
        not is_exactly(context, RunContext)
        or not is_exactly(items, list, tuple)
        or not is_exactly(more, bool)
        or not is_exactly(partial, bool)
        or len(items) > MAX_RESULTS
        or not all(_item_ok(item) for item in items)
    ):
        raise InvalidEnvelope(_INVALID)
    try:
        incomplete = (SCOPE_INCOMPLETE,) if partial else ()
        warnings = run_warnings(context.warnings + incomplete, context.subject.kind)
        made = [_result(item) for item in items]
    except (ValueError, InvalidCitation):
        raise InvalidEnvelope(_INVALID) from None
    return Envelope(warnings, tuple(r for r in made if r is not None), more)


def citation_json(citation: Citation) -> dict[str, object]:
    """The JSON form of one citation, the same in every body."""
    return {
        "link": citation.link,
        "revision": citation.revision,
        "revision_id": str(citation.revision_id),
        "captured_at": captured_text(citation.captured_at),
        "anchor": citation.anchor,
    }


def result_json(result: Result) -> dict[str, object]:
    """The JSON form of one result, the same in every body."""
    return {
        "asset": str(result.asset_id),
        "source": str(result.source_id),
        "path": result.path,
        "title": result.title,
        "citation": citation_json(result.citation),
        "warnings": list(result.warnings),
        "content": result.content,
    }


def encode(body: dict[str, object]) -> bytes:
    """One body as deterministic UTF-8 bytes: :class:`TooLarge` over the size limit,
    ``InvalidEnvelope`` when it cannot be rendered."""
    try:
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode(
            "utf-8", errors="strict"
        )
    except (ValueError, TypeError):
        raise InvalidEnvelope(_TOO_BIG) from None
    if len(data) > MAX_BODY_BYTES:
        raise TooLarge(_TOO_BIG)
    return data


def render(envelope: Envelope) -> bytes:
    """The one JSON form of ``envelope``: deterministic UTF-8 bytes."""
    if not is_exactly(envelope, Envelope):
        raise InvalidEnvelope(_INVALID)
    body: dict[str, object] = {
        "format": FORMAT,
        "warnings": list(envelope.warnings),
        "evidence": EVIDENCE_NOTICE,
        "results": [result_json(result) for result in envelope.results],
        "more": envelope.more,
    }
    return encode(body)


def respond(body: bytes) -> Response:
    """The success answer: ``body`` as JSON with ``Cache-Control: no-store``."""
    if not is_exactly(body, bytes):
        raise TypeError("the body must be bytes")
    return Response(
        content=body, media_type="application/json", headers={"Cache-Control": NO_STORE}
    )
