"""``GET /related/{asset_id}``: spec section 5, ``related(asset_id, types, depth)``
(``docs/work/M10-5.md``). The one run has one read-only snapshot; nothing is cached or logged.

Every outcome after the authentication and the rate limit takes the caller's turn and leaves at a
step of time (``brain.api.walk_turns``, ``docs/work/M10-21.md``).
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager
from uuid import UUID

from fastapi import FastAPI, Request, Response

from brain.api.cited_calc import citable, item
from brain.api.envelope import TooLarge, build, encode, respond
from brain.api.refusals import invalid_request, not_found
from brain.api.related_calc import (
    body,
    connected,
    kept_edges,
    node_ids,
    shown_sources,
)
from brain.api.related_query_policy import InvalidQuery, RelatedQuery, parse
from brain.api.run_headers import path_id
from brain.api.run_identity import RunContext
from brain.api.run_reads import RunSnapshot, read_in_run
from brain.api.walk_turns import Turns, left_of
from brain.core.identity import Caller
from brain.permissions.revision_facts import MAX_ASSETS, RevisionFacts, current
from brain.permissions.source_notes import partial_sources
from brain.relationships.related_types import Related, RelatedEdge
from brain.relationships.traversal import related


async def _cited(run: RunSnapshot, result: Related, root: UUID) -> dict[UUID, RevisionFacts]:
    """The facts of every asset of ``result`` that an answer may show."""
    ids = {root}.union(
        (asset.id for asset in result.nodes),
        (row.asset.id for edge in result.edges for row in edge.evidence),
    )
    wanted = sorted(ids)
    facts: dict[UUID, RevisionFacts] = {}
    for start in range(0, len(wanted), MAX_ASSETS):
        facts |= await current(
            run.conn,
            run.context.subject,
            run.context.scope,
            wanted[start : start + MAX_ASSETS],
            freshness=run.freshness,
            cache=run.cache,
        )
    return {key: value for key, value in facts.items() if citable(value)}


def _fit(
    context: RunContext,
    result: Related,
    root: UUID,
    cited: Mapping[UUID, RevisionFacts],
    partial: frozenset[UUID],
) -> bytes:
    """The body. While it is too large the edges are halved from the end (decision 9), so that a
    well-linked root is not a permanent 503; it depends on shown data only."""
    edges: tuple[RelatedEdge, ...] = kept_edges(result, root, cited)
    more = result.more
    while True:
        nodes = node_ids(result, root, edges)
        shown = shown_sources(nodes, edges, cited)
        made = build(
            context,
            [item(cited[node]) for node in nodes],
            more=more,
            partial=not shown.isdisjoint(partial),
        )
        try:
            return encode(body(made, edges, cited))
        except TooLarge:
            if len(edges) < 2:
                raise
            edges = connected(root, edges[: len(edges) // 2])
            more = True


async def _answer(run: RunSnapshot, root: UUID, query: RelatedQuery) -> bytes | None:
    """The body for ``root``, or ``None`` when the run may not see it or cannot cite it."""
    context = run.context
    result = await related(
        run.conn,
        context.subject,
        context.scope,
        root,
        predicates=query.types,
        depth=query.depth,
        limit=query.limit,
        freshness=run.freshness,
        cache=run.cache,
    )
    if result.root is None:
        return None
    cited = await _cited(run, result, root)
    if root not in cited:
        return None
    partial = await partial_sources(
        run.conn,
        context.subject,
        context.scope,
        {facts.asset.source_id for facts in cited.values()},
    )
    return _fit(context, result, root, cited, partial)


def mount(app: FastAPI) -> None:
    """Add the route to ``app``."""
    turns = Turns()

    async def related_to_asset(asset_id: str, request: Request, response: Response) -> Response:
        """The relationships around one asset, as the caller may see them.

        The path id and the parameters are checked before the run is authenticated or rate
        limited: a malformed request is answered by its syntax alone.

        One 404 for an asset that does not exist, that the run may not see, or that cannot be
        cited.

        ``limit`` counts edges before those without a citation are left out, so an answer can hold
        fewer edges, even none, with ``more`` true.

        ``object: null`` means "not resolved to an item this answer can show". It does not say
        why, and does not mean that the item does not exist.

        An edge shows at most 20 support rows (``more_support``). ``inferred`` is judged over all
        of them, so an edge can show only inferred rows without that warning.

        ``key`` and ``qualifier``, like ``title``, ``path`` and the ``link`` and the ``revision`` of
        a citation, are untrusted source text.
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
            return await _answer(run, wanted, chosen)

        def turn(caller: Caller) -> AbstractAsyncContextManager[None]:
            bound = request.app.state.run_identity.run_timeout
            left = left_of(request.receive)
            return turns.turn((caller.kind, caller.identity), bound, left)

        answer = await read_in_run(request, response, read, admission=turn)
        if answer is None:
            raise not_found()
        return respond(answer)

    app.add_api_route("/related/{asset_id}", related_to_asset, methods=["GET"])
