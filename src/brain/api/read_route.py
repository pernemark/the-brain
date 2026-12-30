"""``GET /read/{asset_id}``: spec section 5, ``read(ref, range)`` (``docs/work/M10-4.md``).

``brain.permissions.revision_facts`` decides first; only for a revision it gives, and that can be
cited, is anything read from the extraction tables or the content store, and by that revision's id
alone. The one run has one read-only snapshot. Nothing is cached or logged, so nothing is known of
an earlier piece of the same text: every request is decided anew (``docs/work/M10-15.md``).
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from uuid import UUID

from fastapi import FastAPI, Request, Response

from brain.api.cited_calc import citable
from brain.api.envelope import respond
from brain.api.read_calc import MAX_MISSING, answer, unavailable
from brain.api.read_query_policy import InvalidQuery, ReadQuery, parse
from brain.api.read_store import MAX_RESULT_BYTES, MAX_SOURCE_BYTES, DecodeThread
from brain.api.refusals import invalid_request, not_found
from brain.api.run_headers import path_id
from brain.api.run_reads import RunSnapshot, read_in_run
from brain.extraction.excerpts import text_for
from brain.extraction.records import Blobs
from brain.extraction.slices import OffLoop
from brain.permissions.revision_facts import (
    UNAVAILABLE,
    RevisionFacts,
    Unavailable,
    current,
    pinned,
)
from brain.permissions.source_notes import partial_sources


class StoreUnavailable(Exception):
    """This process has no content store. Fixed text."""


async def _current(run: RunSnapshot, asset: UUID) -> RevisionFacts | None:
    found = await current(
        run.conn,
        run.context.subject,
        run.context.scope,
        [asset],
        freshness=run.freshness,
        cache=run.cache,
    )
    return found.get(asset)


async def _facts(
    run: RunSnapshot, asset: UUID, revision: str | None
) -> RevisionFacts | Unavailable | None:
    """The revision to read, ``UNAVAILABLE``, or ``None``: the run may not see the asset, or no
    answer can cite it. An older revision that cannot be cited is one that does not exist."""
    if revision is None:
        found: RevisionFacts | Unavailable | None = await _current(run, asset)
    else:
        found = await pinned(
            run.conn,
            run.context.subject,
            run.context.scope,
            asset,
            revision,
            freshness=run.freshness,
            cache=run.cache,
        )
    if found is None or (isinstance(found, RevisionFacts) and citable(found)):
        return found
    if revision is None:
        return None
    # An item that cannot be cited is the 404 for every revision asked for.
    now = await _current(run, asset)
    return UNAVAILABLE if now is None or citable(now) else None


async def _answer(
    run: RunSnapshot, asset: UUID, query: ReadQuery, store: Blobs, work: OffLoop
) -> bytes | None:
    """The body for ``asset``, or ``None`` when the run may not see it or cannot cite it."""
    context = run.context
    facts = await _facts(run, asset, query.revision)
    if facts is None:
        return None
    if isinstance(facts, Unavailable):
        return unavailable(context)
    found = await text_for(
        run.conn,
        store,
        facts.revision_id,
        query.anchor,
        extracted=query.extracted,
        start=query.start,
        limit=query.limit,
        max_failures=MAX_MISSING,
        max_result_bytes=MAX_RESULT_BYTES,
        max_source_bytes=MAX_SOURCE_BYTES,
        work=work,
    )
    source = facts.asset.source_id
    partial = await partial_sources(run.conn, context.subject, context.scope, [source])
    return answer(context, facts, found, partial=bool(partial))


def mount(
    app: FastAPI,
    store: Callable[[], Blobs | None],
    slot: Callable[[], AbstractAsyncContextManager[None]],
) -> None:
    """Add the route to ``app``; ``store`` gives the process's content store, or none, and each run
    holds one ``slot`` (``brain.api.hold_bound``) around its connection."""

    decoder = DecodeThread()  # one per app

    async def read_item(asset_id: str, request: Request, response: Response) -> Response:
        """The text of one item at a place, as a citation names it: ``revision`` and ``range`` are
        its ``revision`` and ``anchor``. Without them, the current revision and the whole item.

        The path id and the parameters are checked before the run is authenticated or rate
        limited: a malformed request is answered by its syntax alone.

        One 404 for an item that does not exist, that the run may not see, or that cannot be
        cited. For an item it may see, ``status`` says whether the text is given. A revision that
        cannot be read is ``revision_unavailable``, never another revision and never the reason:
        without ``revision`` the current text is given, if the caller may see it.

        ``lines=`` gives the exact lines of the source: for an HTML page with all that its extracted
        text leaves out (tags and attribute values, comments, scripts, styles, the head). Every
        other range, and the whole of a web page or an office file, gives the extracted text.
        ``missing`` names the parts there that could not be read, at most 100 of them.

        ``form=extracted`` gives the text of the stored extraction instead, for every type and
        range: the passage that ``search`` shows of a document stands in it word for word. With
        ``lines=`` every element that overlaps the lines is given whole, so the ``anchor`` of the
        citation can be wider than the one asked for. It never falls back to the source.

        A long text comes in pieces: go on with ``start`` = ``next``, the ``revision`` of the
        citation and the same ``form``. If the file is extracted again in between, an offset can
        point elsewhere in an extracted text; the citation stays right.

        ``title``, ``path`` and ``content``, and the ``link``, the ``revision`` and the sheet names
        in the ``anchor`` of a citation, are untrusted source text.
        """
        wanted = path_id(asset_id)
        if wanted is None:
            raise not_found()
        try:
            query = parse(request.query_params.multi_items())
        except InvalidQuery:
            query = None
        if query is None:  # raised outside the handler: the refusal chains no exception
            raise invalid_request()
        chosen = query

        async def read(run: RunSnapshot) -> bytes | None:
            found = store()
            if found is None:
                raise StoreUnavailable("the content store is not available")
            return await _answer(run, wanted, chosen, found, decoder.work)

        made = await read_in_run(request, response, read, admission=lambda _caller: slot())
        if made is None:
            raise not_found()
        return respond(made)

    app.add_api_route("/read/{asset_id}", read_item, methods=["GET"])
