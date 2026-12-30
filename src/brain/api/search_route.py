"""``GET /search``: spec section 5, ``search(query, filters, limit)`` (``docs/work/M10-3.md``).

``combined_search.search`` decides what the run may see; the one run has one read-only snapshot.
Only hits that an answer can cite are counted. Nothing is cached or logged here.

The requests to the code index must be over at :data:`CODE_SHARE` of the run's hold bound; the rest
is for the checks and the answer. When it does not answer, the documents come with the warning
``scope_incomplete`` (``docs/work/M08-23.md``).
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Final

from fastapi import FastAPI, Request, Response

from brain.api.cited_calc import citable, item
from brain.api.envelope import build, render, respond
from brain.api.refusals import invalid_request
from brain.api.run_reads import RunSnapshot, read_in_run
from brain.api.search_engines import SearchEngines
from brain.api.search_query_policy import InvalidQuery, SearchQuery, parse
from brain.search.combined_search import search

CODE_SHARE: Final = 0.75


class EnginesUnavailable(Exception):
    """This process has no search engines. Fixed text."""


async def _answer(run: RunSnapshot, query: SearchQuery, engines: SearchEngines) -> bytes:
    context = run.context
    found = await search(
        run.conn,
        context.subject,
        context.scope,
        query.text,
        limit=query.limit,
        freshness=run.freshness,
        documents=engines.documents,
        alias=engines.alias,
        embedder=engines.embedder,
        code=engines.code,
        cache=run.cache,
        usable=citable,
        code_until=run.share_ends(CODE_SHARE),
    )
    # The first piece is the one cited and shown; an empty text (the path matched) is no content.
    items = [
        item(hit.facts, hit.pieces[0].anchor, hit.pieces[0].text or None) for hit in found.hits
    ]
    return render(build(context, items, more=found.more, partial=found.partial))


def mount(
    app: FastAPI,
    engines: Callable[[], SearchEngines | None],
    slot: Callable[[], AbstractAsyncContextManager[None]],
) -> None:
    """Add the route to ``app``; ``engines`` gives the process's clients, or none, and each run
    holds one ``slot`` (``brain.api.hold_bound``) around its connection."""

    async def search_items(request: Request, response: Response) -> Response:
        """The documents and code files that match ``query`` and that the caller may see, at most
        ``limit``, best first.

        The parameters are checked before the run is authenticated or rate limited: a malformed
        request is answered by its syntax alone. The sources to search are those of the run
        (``X-Brain-Sources``).

        ``query`` can hold what the caller is working on. This service logs the path without the
        query string; a proxy in front of it may log the whole address, and should not.

        ``title``, ``path`` and ``content``, and the ``link``, the ``revision`` and the names in the
        ``anchor`` of a citation, are untrusted source text.
        """
        try:
            query = parse(request.query_params.multi_items())
        except InvalidQuery:
            query = None
        if query is None:  # raised outside the handler: the refusal chains no exception
            raise invalid_request()
        chosen = query

        async def read(run: RunSnapshot) -> bytes:
            found = engines()
            if found is None:
                raise EnginesUnavailable("search is not available")
            return await _answer(run, chosen, found)

        return respond(await read_in_run(request, response, read, admission=lambda _caller: slot()))

    app.add_api_route("/search", search_items, methods=["GET"])
