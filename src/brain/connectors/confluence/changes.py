"""``changes`` for Confluence (M06-2 decision 7).

One call reads one content search page (at most 100 results) of
``space in (<keys>) and type in (page, blogpost, attachment) [and lastmodified >= "<since>"]
order by lastmodified asc`` at the checkpoint's offset. A result that is not ``current``, of
another type, of a space that is not configured, with a malformed id, version or download link,
or an attachment whose container fails discover's rule, is left out. Each change has the
collection id ``discover`` gives and the change key ``<id>:<version>``.

No count rule applies: a pass spans several calls and is ordered by modification time, so a
``totalSize`` that grows or falls is normal. Any error raises before a batch is returned, so the
checkpoint never advances past a page that raised. Deletions, trashing, archiving and moves out of
a configured space are observed by reconcile and by ``ItemGone`` from ``fetch``.

Residual risk: an entry modified again while a pass pages moves to the end, so the entry at the
next page boundary can be skipped. It was last modified at or after the pass's ``since``; if that
is within 36 hours before the pass's start the next pass reads it, else only reconcile repairs it.
"""

from __future__ import annotations

from datetime import datetime

from brain.connectors.confluence.checkpoint_policy import MAX_START, PassState, dump, next_pass
from brain.connectors.confluence.client import Client
from brain.connectors.confluence.config import ConfluenceConfig
from brain.connectors.confluence.errors import ConfluenceError
from brain.connectors.confluence.items import Built, build
from brain.connectors.confluence.items_policy import TYPES, changes_cql
from brain.connectors.confluence.listing import page
from brain.connectors.confluence.sync import Tally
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


async def changes(
    client: Client, config: ConfluenceConfig, state: PassState, now: datetime
) -> tuple[ChangeBatch, Tally]:
    """One batch from ``state``."""
    cql = changes_cql(config.spaces, state.since)
    current = await page(client, cql, state.start, need_total=False)
    tally = Tally()
    found: list[Change] = []
    for result in current.entries:
        built = build(result, config.spaces, TYPES, config.context)
        if type(built) is not Built:
            tally.left_out += built is None
            tally.skipped += built is not None
            continue
        if built.external_id not in tally.seen:
            tally.seen.add(built.external_id)
            found.append(_change(built))
    if current.last:
        following = next_pass(state, now)
    elif current.next_start > MAX_START:
        raise ConfluenceError("listing")
    else:
        following = PassState(state.since, state.pass_start, current.next_start)
    return ChangeBatch(found, Checkpoint(dump(following)), current.last), tally
