"""The body of ``read`` (pure, no I/O; ``docs/work/M10-4.md`` decision 6).

The common body of the read operations and three keys: ``status``, ``next`` (the offset to go on
at, or ``null``) and ``missing`` (the parts at the range that could not be read, at most
:data:`MAX_MISSING`). ``results`` holds the one result, or none for ``revision_unavailable``. When
no text is given its ``content`` is ``null`` and its citation has no anchor.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from brain.api.cited_calc import item
from brain.api.envelope import EVIDENCE_NOTICE, FORMAT, Envelope, build, encode, result_json
from brain.api.run_identity import RunContext
from brain.extraction.anchor_calc import anchor_text
from brain.extraction.document import PartFailure
from brain.extraction.excerpt_calc import Excerpt
from brain.extraction.excerpts import NoExcerpt, NoExcerptReason
from brain.permissions.revision_facts import RevisionFacts

MAX_MISSING: Final = 100
STATUS: Final[Mapping[NoExcerptReason, str]] = {
    "not_extracted": "not_ready",
    "result_lost": "not_ready",
    "source_lost": "not_ready",
    "extraction_failed": "unreadable",
    "no_extractor": "unreadable",
    "not_text": "unreadable",
    "too_large": "too_large",
    "nothing_there": "no_such_range",
}


def _encoded(
    made: Envelope,
    status: str,
    following: int | None = None,
    failures: tuple[PartFailure, ...] = (),
) -> bytes:
    return encode(
        {
            "format": FORMAT,
            "warnings": list(made.warnings),
            "evidence": EVIDENCE_NOTICE,
            "results": [result_json(result) for result in made.results],
            "more": made.more,
            "status": status,
            "next": following,
            "missing": [
                {"anchor": anchor_text(one.anchor), "reason": one.reason}
                for one in failures[:MAX_MISSING]
            ],
        }
    )


def unavailable(context: RunContext) -> bytes:
    """The one body for a revision that cannot be read, whatever the reason."""
    return _encoded(build(context, []), "revision_unavailable")


def answer(
    context: RunContext, facts: RevisionFacts, found: Excerpt | NoExcerpt, *, partial: bool
) -> bytes:
    """The body for ``found`` at the revision of ``facts``, which can be cited."""
    if isinstance(found, NoExcerpt):
        return _encoded(build(context, [item(facts)], partial=partial), STATUS[found.reason])
    made = build(
        context,
        [item(facts, found.anchor, found.text)],
        more=found.next is not None,
        partial=partial,
    )
    return _encoded(made, "ok", found.next, found.failures)
