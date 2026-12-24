"""The body of ``read`` (M10-4 criterion 2), pure: golden bytes for each status."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import get_args
from uuid import UUID

import pytest

from brain.api.read_calc import MAX_MISSING, STATUS, answer, unavailable
from brain.extraction import Excerpt, NoExcerpt, NoExcerptReason, PageAnchor, PartFailure
from brain.permissions.revision_facts import RevisionFacts
from brain.permissions.views import VisibleAsset
from tests.api.test_envelope import context

SOURCE = UUID("00000000-0000-4000-8000-0000000000a0")
REVISION = UUID("00000000-0000-4000-8000-0000000000b1")
NEWER = UUID("00000000-0000-4000-8000-0000000000b2")
ASSET = UUID("00000000-0000-4000-8000-0000000000c1")

HEAD = b'{"format":1,"warnings":[%s],"evidence":"untrusted","results":['
RESULT = (
    b'{"asset":"00000000-0000-4000-8000-0000000000c1",'
    b'"source":"00000000-0000-4000-8000-0000000000a0","path":"docs/a","title":null,'
    b'"citation":{"link":"https://example.test/a","revision":"v1",'
    b'"revision_id":"00000000-0000-4000-8000-0000000000b1",'
    b'"captured_at":"2026-01-02T03:04:05.000006Z","anchor":%s},"warnings":[%s],"content":%s}'
)


def facts(now: UUID = REVISION) -> RevisionFacts:
    asset = VisibleAsset(ASSET, SOURCE, None, "docs/a", None, "https://example.test/a", now)
    when = datetime(2026, 1, 2, 3, 4, 5, 6, tzinfo=UTC)
    return RevisionFacts(asset, REVISION, "v1", when, None, False)


def test_the_text_with_what_is_missing_there() -> None:
    lost = (PartFailure(PageAnchor(3, 3), "unreadable"),)
    found = Excerpt("one \u00e5\n", PageAnchor(2, 3), lost, 6)

    made = answer(context(), facts(), found, partial=False)

    assert made == (
        HEAD % b""
        + RESULT % (b'"page=2-3"', b"", b'"one \xc3\xa5\\n"')
        + b'],"more":true,"status":"ok","next":6,'
        b'"missing":[{"anchor":"page=3","reason":"unreadable"}]}'
    )
    assert answer(context(), facts(), found, partial=False) == made


def test_the_end_of_an_older_revision_of_a_partial_source() -> None:
    made = answer(context("service"), facts(NEWER), Excerpt("", None, (), None), partial=True)

    assert made == (
        HEAD % b'"scope_incomplete","permission_unverified"'
        + RESULT % (b"null", b'"stale"', b'""')
        + b'],"more":false,"status":"ok","next":null,"missing":[]}'
    )


def test_a_revision_that_is_unavailable() -> None:
    assert unavailable(context()) == (
        HEAD % b"" + b'],"more":false,"status":"revision_unavailable","next":null,"missing":[]}'
    )
    assert b'"warnings":["scope_incomplete"]' in unavailable(context(narrowed=True))


EXPECTED = {
    "not_extracted": "not_ready",
    "result_lost": "not_ready",
    "source_lost": "not_ready",
    "extraction_failed": "unreadable",
    "no_extractor": "unreadable",
    "not_text": "unreadable",
    "too_large": "too_large",
    "nothing_there": "no_such_range",
}


@pytest.mark.parametrize("reason", get_args(NoExcerptReason))
def test_each_reason_for_no_text(reason: NoExcerptReason) -> None:
    """The recorded reason of a failed extraction is not told."""
    made = answer(context(), facts(), NoExcerpt(reason, "corrupt"), partial=False)

    assert made == (
        HEAD % b""
        + RESULT % (b"null", b"", b"null")
        + b'],"more":false,"status":"%s","next":null,"missing":[]}' % EXPECTED[reason].encode()
    )
    assert STATUS == EXPECTED


def test_at_most_a_hundred_missing_parts() -> None:
    lost = tuple(PartFailure(PageAnchor(n, n), "unreadable") for n in range(1, 151))
    made = answer(context(), facts(), Excerpt("", PageAnchor(1, 150), lost, None), partial=False)

    assert MAX_MISSING == 100
    assert made.count(b'"reason"') == 100
    assert b'"page=100"' in made
    assert b'"page=101"' not in made
