"""The question of one more ``fetch``, for a connector without ``still_gives``, and the answers of
any question (``docs/work/M12-100.md`` decision 2, ``docs/work/M12-118.md`` decision 3).

``brain.core.content_confirm`` says when it is asked. Nothing of what a fetch returns here is
stored, only its size is counted. It decides nothing about who may see content.
"""

from __future__ import annotations

from brain.core.connector_api import (
    ConnectorError,
    FetchedItem,
    ItemDenied,
    ItemGone,
    ItemRef,
    ItemTooLarge,
    RateLimited,
    Source,
)
from brain.core.item_reads import Content, FetchMeter, ItemCalls
from brain.core.name_calc import Name

YES = "yes"  # the source gave it after the read
NO = "no"  # it gives something else
FAILED = "failed"  # no answer
GONE = "gone"
DENIED = "denied"


async def _again(
    connector: ItemCalls, source: Source, asked: ItemRef, meter: FetchMeter
) -> FetchedItem | ItemTooLarge | str:
    """The item, the refused size, or the answer that an error is. A rate limit is let through."""
    try:
        item = await connector.fetch(source, asked)
    except RateLimited:
        raise
    except ItemGone:
        return GONE
    except ItemDenied:
        return DENIED
    except ItemTooLarge as error:
        return error
    except ConnectorError:
        return FAILED
    meter.fetched += len(item.content)
    return item


async def same_content(
    connector: ItemCalls,
    source: Source,
    asked: ItemRef,
    content_hash: str,
    content: Content | None,
    meter: FetchMeter,
) -> str:
    """Whether the source still gives that content. ``content`` is content that was just fetched,
    whose title and link are compared too; None for an item at rest."""
    item = await _again(connector, source, asked, meter)
    if isinstance(item, str):
        return item
    if isinstance(item, ItemTooLarge):  # no answer: the content has not been seen to move
        return FAILED
    same = (item.source_revision, item.path, item.content_hash) == (
        asked.source_revision,
        asked.path,
        content_hash,
    )
    if content is not None:
        same = same and (item.title, item.canonical_url) == (content.title, content.canonical_url)
    return YES if same else NO


async def same_name(
    connector: ItemCalls, source: Source, asked: ItemRef, name: Name, meter: FetchMeter
) -> str:
    """Whether a ``fetch`` still names the item as it is to be shown: in the value of
    ``ItemTooLarge``, or in the item it returns. A refused size without a value is a no."""
    item = await _again(connector, source, asked, meter)
    if isinstance(item, str):
        return item
    given = item.seen if isinstance(item, ItemTooLarge) else item
    if given is None:
        return NO
    named = name.given_as(given.source_revision, given.path, given.title, given.canonical_url)
    return YES if named else NO
