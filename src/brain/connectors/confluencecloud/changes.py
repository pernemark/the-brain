"""``changes`` for Confluence Cloud (M06-15 decision 6; M06-2 decision 7).

One call reads one page of the content search
``space in (<keys>) and type in (page, blogpost, attachment) [and lastmodified >= "<since>"]
order by lastmodified asc`` from the checkpoint's cursor. A ``400`` for a request with a cursor
starts the pass again from the same ``since``; one without raises. Any error raises before a batch
is returned, so the checkpoint never advances past a page that raised. Deletions are observed by
reconcile and by ``ItemGone`` from ``fetch``.
"""

from __future__ import annotations

from datetime import datetime

from brain.connectors.confluencecloud.checkpoint_policy import PassState, dump, next_pass
from brain.connectors.confluencecloud.client import BadRequest, Client
from brain.connectors.confluencecloud.config import CloudConfig
from brain.connectors.confluencecloud.cursor_paging import CursorPage, PageRefused, cursor_page
from brain.connectors.confluencecloud.items import Built, search_item
from brain.connectors.confluencecloud.items_policy import changes_cql
from brain.connectors.confluencecloud.site import check_listing_site
from brain.connectors.confluencecloud.sync import SEARCH_EXPAND, SEARCH_SIZE, Tally
from brain.core.connector_api import Change, ChangeBatch, Checkpoint


def _change(built: Built) -> Change:
    return Change(
        "changed",
        built.external_id,
        built.change_key,
        path=built.path,
        source_revision=built.revision,
        title=built.title,
        collection_id=built.collection_id,
    )


async def _page(
    client: Client, config: CloudConfig, since: str | None, cursor: str | None
) -> CursorPage:
    query = (
        ("cql", changes_cql(config.spaces, since)),
        ("expand", SEARCH_EXPAND),
        ("limit", SEARCH_SIZE),
    )
    body = None
    if cursor is not None:
        try:
            asked = (*query, ("cursor", cursor))
            body = await client.get("v1", ("content", "search"), asked, bad_request=True)
        except BadRequest:
            cursor = None  # the source no longer takes the cursor: the pass starts again
    if body is None:
        body = await client.get("v1", ("content", "search"), query)
    check_listing_site(config, body)
    refused = False
    try:
        return cursor_page(body, set() if cursor is None else {cursor})
    except PageRefused:
        refused = True
    assert refused
    raise client.fail("malformed")


async def changes(
    client: Client, config: CloudConfig, state: PassState, now: datetime
) -> tuple[ChangeBatch, Tally]:
    """One batch from ``state``."""
    current = await _page(client, config, state.since, state.cursor)
    tally = Tally()
    found: list[Change] = []
    for result in current.entries:
        built = search_item(result if type(result) is dict else {}, config.spaces)
        if type(built) is not Built:
            tally.left_out += built is None
            tally.skipped += built is not None
            continue
        if built.external_id not in tally.seen:
            tally.seen.add(built.external_id)
            found.append(_change(built))
    done = current.cursor is None
    following = (
        next_pass(state, now) if done else PassState(state.since, state.pass_start, current.cursor)
    )
    return ChangeBatch(found, Checkpoint(dump(following)), done), tally
