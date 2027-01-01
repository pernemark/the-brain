"""Whether the source still gives a content after its permissions were read
(``docs/work/M12-100.md`` decisions 1 to 3 and 5).

A read of the permissions counts for a content if the source still gave that content after the
read. The caller reads the content and then the permissions, and hands both over as a
:class:`Claim`; :func:`resolve` asks. It writes nothing and decides nothing about who may see
content: ``brain.core.content_writes`` takes the answers.

**The question** is ``still_gives`` for up to ``MOST`` claims at once, or, for a connector without
that call, one more ``fetch`` of each, whose content is not stored: the revision, the path and the
hash of the content are compared, and for content that was just fetched the title and the link too
(amendment 3, point 15; ``still_gives`` says nothing of them, and neither is asked of an item at
rest). An error is no answer (:data:`FAILED`), which is not a
:data:`NO`: the content has not been seen to move. ``ItemGone`` and ``ItemDenied`` of a ``fetch``
are said as they are.

**Directly before the question** a read that does not say ``at_one_moment`` is made again
(``docs/work/M12-104.md``, ``brain.core.second_read``): content, permissions, permissions again,
question. With ``permissions_of`` the second read of up to ``MOST`` claims is one call. An item at
rest is not asked where nobody new is left, and nothing is asked where the second read is not
``known``. A second read that is a kept answer is handled as a question that got a no.

**An item without content** (too large, its fetch failed, listed as skipped) shows a name, its
path, title and link (``docs/work/M12-118.md``). Its claim has no ``content_hash``, and where
somebody could gain it has the ``name`` that the item shows after the write, which is asked about
like a content: ``still_gives`` with that path and revision, or one more ``fetch``, whose
``ItemTooLarge.seen`` or returned item must name the same revision, path, title and link. A claim
without a ``name`` is read twice and answered no. There is no exception to D5 for it.

**Content that was just fetched and gets a no** is read once more: ``fetch``, stored, then the
permissions, the permissions again, then one question for the second content. With the call, first
every ``fetch`` of the group, then the permissions, then one question. Once only.

Each answer is kept on its claim as it comes: a connector without ``still_gives`` is asked for one
claim at a time, and the second round of a no follows it directly.

A rate limit ends the asking and is returned: the claims without an answer keep the last read that
was made, and the caller records of it only what it takes away (decision 8). ``RateLimited`` is the
one error that comes out, besides the store's and the database's.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from brain.core.catalog.evidence_values import lacks_a_principal
from brain.core.connector_api import (
    ItemRef,
    RateLimited,
    Source,
)
from brain.core.connector_still_gives import MAX_STILL_GIVES, NoAnswer
from brain.core.content_store import ContentStore
from brain.core.fetch_question import DENIED, FAILED, GONE, NO, YES, same_content, same_name
from brain.core.item_reads import DENIED as FETCH_DENIED
from brain.core.item_reads import GONE as FETCH_GONE
from brain.core.item_reads import KNOWN, Fetch, FetchMeter, Read, Reads, read_many
from brain.core.job_types import Clock
from brain.core.known_binding import BoundConnector
from brain.core.name_calc import Name
from brain.core.second_read import agreed
from brain.core.store_refusals import Refusals

MOST: Final = MAX_STILL_GIVES


@dataclass
class Claim:
    """One item whose read waits for its question. ``ref`` names the item as the event or listing
    did, for a second fetch; ``asked`` and ``content_hash`` are the content in question. ``fetch``
    is None for an item at rest, whose content was not fetched. ``content_hash`` is None for an
    item without content: ``name`` is then what is asked about (None: nothing can be), and
    ``changes`` says that the write shows another name, so that it is asked whomever the read
    names."""

    ref: ItemRef
    fetch: Fetch | None
    read: Read
    asked: ItemRef
    content_hash: str | None
    held: tuple[str, ...] = ()  # at rest: whom the current known evidence names
    answer: str | None = None  # None: not answered
    not_stored: bool = False  # the store did not take the content of the second fetch
    name: Name | None = None
    changes: bool = True

    @property
    def confirmed(self) -> tuple[str, str] | Name | None:
        """What the read counts for: the revision and path of a content, or a name."""
        if self.answer != YES:
            return None
        if self.content_hash is None:
            return self.name
        assert self.asked.source_revision is not None
        assert self.asked.path is not None
        return self.asked.source_revision, self.asked.path


def fetched_claim(ref: ItemRef, fetch: Fetch | None, read: Read) -> Claim | None:
    """The claim of content that was fetched; None where there is nothing to ask: no content (a
    fetch that failed gives nobody anything), or a read that gives nobody anything."""
    content = None if fetch is None else fetch.content
    if content is None or read.status != KNOWN:
        return None
    asked = ItemRef(ref.external_id, content.path, content.source_revision)
    return Claim(ref, fetch, read, asked, content.content_hash)


@dataclass
class Asker:
    """What the questions of one batch or slice are asked with."""

    connector: BoundConnector
    source: Source
    store: ContentStore
    clock: Clock
    meter: FetchMeter
    refusals: Refusals


async def resolve(asker: Asker, claims: Sequence[Claim]) -> RateLimited | None:
    """Answer the claims, up to a rate limit, which is returned."""
    together = asker.connector.answers_still_gives or asker.connector.answers_groups
    size = MOST if together else 1
    try:
        for start in range(0, len(claims), size):
            await _confirm(asker, claims[start : start + size])
    except RateLimited as error:
        return error
    return None


async def _confirm(asker: Asker, claims: Sequence[Claim]) -> None:
    kept = await _read_again(asker, claims)
    for claim in claims:
        if claim.content_hash is None and claim.name is None:  # nothing to ask about
            claim.answer = NO
    asked = [claim for claim in claims if claim.answer is None and claim not in kept]
    size = MOST if asker.connector.answers_still_gives else 1
    for start in range(0, len(asked), size):
        part = asked[start : start + size]
        answered = zip(part, await _ask(asker, part), strict=True)
        await _settle(asker, list(answered))
    await _settle(asker, [(claim, NO) for claim in kept if claim.answer is None])


async def _settle(asker: Asker, answered: Sequence[tuple[Claim, str]]) -> None:
    """Keep the answers, and read once more the fetched content that got a no."""
    moved: list[Claim] = []
    for claim, answer in answered:
        if answer == NO and claim.fetch is not None and claim.content_hash is not None:
            moved.append(claim)
        else:
            claim.answer = answer
    await _second_round(asker, moved)


async def _second_round(asker: Asker, moved: Sequence[Claim]) -> None:
    again = await _fetch_again(asker, moved)
    by_id = {claim.ref.external_id: (claim, fetch) for claim, fetch in again}
    reads = await _permissions(asker, [claim for claim, _ in again])
    asked: list[Claim] = []
    for ext, read in reads.found.items():
        claim, fetch = by_id[ext]
        content = fetch.content
        assert content is not None
        # the second content and the second read are taken together, or neither
        claim.fetch, claim.read = fetch, read
        claim.asked = ItemRef(ext, content.path, content.source_revision)
        claim.content_hash = content.content_hash
        if read.status == KNOWN:
            asked.append(claim)
        else:
            claim.answer = NO
    if reads.limit is not None:
        raise reads.limit
    kept = await _read_again(asker, asked)
    for claim in kept:
        claim.answer = NO
    asked = [claim for claim in asked if claim.answer is None]
    for claim, answer in zip(asked, await _ask(asker, asked), strict=True):
        claim.answer = answer


async def _permissions(asker: Asker, claims: Sequence[Claim]) -> Reads:
    refs = tuple(claim.ref for claim in claims)
    return await read_many(asker.connector, asker.source, refs, asker.clock)


async def _read_again(asker: Asker, claims: Sequence[Claim]) -> list[Claim]:
    """The second read of the claims whose read does not say ``at_one_moment``. Returns those that
    got a kept answer; answers those that need no question. A rate limit is raised after what
    was read is taken."""
    twice = {c.ref.external_id: c for c in claims if not c.read.at_one_moment}
    reads = await _permissions(asker, list(twice.values()))
    kept: list[Claim] = []
    for ext, second in reads.found.items():
        claim = twice[ext]
        read = agreed(claim.read, second)
        if read is None:
            kept.append(claim)
            continue
        claim.read = read
        at_rest = claim.fetch is None or (claim.content_hash is None and not claim.changes)
        if read.status != KNOWN or (at_rest and not lacks_a_principal(claim.held, read.principals)):
            claim.answer = NO
    if reads.limit is not None:
        raise reads.limit
    return kept


async def _fetch_again(asker: Asker, moved: Sequence[Claim]) -> list[tuple[Claim, Fetch]]:
    """The second fetch of each, with content. The others have their answer."""
    again: list[tuple[Claim, Fetch]] = []
    for claim in moved:
        fetch = await asker.refusals.fetch(
            asker.connector, asker.source, claim.ref, asker.store, asker.meter
        )
        if fetch is None:
            claim.not_stored, claim.answer = True, NO
        elif fetch.status == FETCH_GONE:
            claim.answer = GONE
        elif fetch.status == FETCH_DENIED:
            claim.answer = DENIED
        elif fetch.content is None:  # it failed, or is too large: there is no second content
            claim.answer = NO
        else:
            again.append((claim, fetch))
    return again


async def _ask(asker: Asker, claims: Sequence[Claim]) -> list[str]:
    """The answer for each claim: at most ``MOST`` of them."""
    if not claims:
        return []
    if asker.connector.answers_still_gives:
        refs = tuple(claim.asked for claim in claims)
        given = await asker.connector.still_gives(asker.source, refs)
        if type(given) is NoAnswer:
            return [FAILED] * len(claims)
        return [YES if claim.asked.external_id in given else NO for claim in claims]
    return [await _fetched(asker, claim) for claim in claims]


async def _fetched(asker: Asker, claim: Claim) -> str:
    """The answer of one more ``fetch``: for the name of an item without content, else for the
    content."""
    connector, source, meter = asker.connector, asker.source, asker.meter
    if claim.content_hash is None:
        assert claim.name is not None
        return await same_name(connector, source, claim.asked, claim.name, meter)
    content = None if claim.fetch is None else claim.fetch.content
    return await same_content(connector, source, claim.asked, claim.content_hash, content, meter)
