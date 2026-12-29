"""``fetch`` for Confluence Cloud (M06-15 decisions 7 and 8): one page, blog post or attachment.

The item is read with the platform clock taken before the read (``fetched_at``).

- **Pages and blog posts:** the content is exactly the ``body.storage`` value of the current
  version, UTF-8, as ``text/html; charset=utf-8``. No rendered view is asked for: it would hold
  what macros show to the account of the connector.
- **Attachments:** the bytes of the documented download of the listed version, over at most one
  redirect.
- **Gone:** a 404 or 410 on the item's own read, a status other than ``current``, a space that
  is not configured (moved out), and for an attachment a holder that is not a ``current`` page or
  blog post.
"""

from __future__ import annotations

from datetime import datetime

from brain.connectors.confluencecloud.client import Client, Clock
from brain.connectors.confluencecloud.config import CloudConfig
from brain.connectors.confluencecloud.errors import ConfluenceCloudError
from brain.connectors.confluencecloud.items import (
    Built,
    Skip,
    as_dict,
    attachment_holder,
    attachment_item,
    content_item,
)
from brain.connectors.confluencecloud.items_policy import (
    PAGE_MEDIA_TYPE,
    clean_title,
    media_type,
    number,
    source_id,
    web_url,
)
from brain.connectors.confluencecloud.site import check_listing_site
from brain.connectors.confluencecloud.sync import CONTENT, SPACE_TYPES
from brain.core.connector_api import FetchedItem, ItemGone, ItemRef, ItemTooLarge


def _gone() -> ItemGone:
    return ItemGone("the Confluence item is gone or no longer synced")


def _too_large() -> ItemTooLarge:
    return ItemTooLarge("the Confluence item is larger than the limit")


def _sent(built: Built | Skip | None, ident: str) -> Built:
    if built is None:
        raise _gone()
    if type(built) is Skip:
        raise ConfluenceCloudError("malformed")
    assert type(built) is Built
    if built.external_id != ident:
        raise _gone()
    return built


async def _space(client: Client, config: CloudConfig, holder: dict[str, object]) -> tuple[str, str]:
    """(key, id) of the holder's space, which must be a configured one that is still synced."""
    ident = number(holder.get("spaceId"))
    if ident is None:
        raise ConfluenceCloudError("malformed")
    body = as_dict(await client.get("v2", ("spaces", ident)))
    key = body.get("key")
    if type(key) is not str or body.get("id") != ident:
        raise ConfluenceCloudError("malformed")
    if key not in config.spaces or body.get("status") != "current":
        raise _gone()
    if body.get("type") not in SPACE_TYPES:
        raise _gone()
    return key, ident


def _storage(body: dict[str, object]) -> bytes:
    storage = as_dict(as_dict(body.get("body")).get("storage"))
    value = storage.get("value")
    if type(value) is not str or storage.get("representation", "storage") != "storage":
        raise ConfluenceCloudError("malformed")
    failed = False
    try:
        return value.encode("utf-8")
    except UnicodeEncodeError:
        failed = True
    assert failed
    raise ConfluenceCloudError("malformed")


def _item(
    config: CloudConfig,
    body: dict[str, object],
    built: Built,
    data: bytes,
    media: str,
    at: datetime,
) -> FetchedItem:
    url = web_url(config.base_url, as_dict(body.get("_links")).get("webui"))
    if url is None:
        raise ConfluenceCloudError("malformed")
    return FetchedItem(
        ref=ItemRef(built.external_id, built.path, built.revision),
        source_revision=built.revision,
        content=data,
        media_type=media,
        title=built.title,
        path=built.path,
        canonical_url=url,
        owner=None,
        fetched_at=at,
    )


async def fetch(
    client: Client, config: CloudConfig, ref: ItemRef, clock: Clock, limit: int
) -> FetchedItem:
    named = source_id(ref.external_id)
    if named is None:
        raise ConfluenceCloudError("ref")
    kind, ident = named
    at = clock()
    if kind != "attachment":
        query = (("body-format", "storage"),)
        body = as_dict(await client.get("v2", (CONTENT[kind], ident), query, item=True))
        check_listing_site(config, body)
        key, space = await _space(client, config, body)
        built = _sent(content_item(kind, body, key, space), ref.external_id)
        data = _storage(body)
        if len(data) > limit:
            raise _too_large()
        return _item(config, body, built, data, PAGE_MEDIA_TYPE, at)
    body = as_dict(await client.get("v2", ("attachments", ident), item=True))
    check_listing_site(config, body)
    holder = attachment_holder(body)
    if holder is None:
        raise _gone()
    held = as_dict(await client.get("v2", (CONTENT[holder[0]], holder[1]), item=True))
    if held.get("status") != "current" or held.get("id") != holder[1]:
        raise _gone()
    key, _ = await _space(client, config, held)
    holders = {holder[1]: clean_title(held.get("title"))}
    built = _sent(attachment_item(body, key, holder[1], holders), ref.external_id)
    size = body.get("fileSize")
    if type(size) is int and size > limit:
        raise _too_large()
    parts = ("content", holder[1], "child", "attachment", ident, "download")
    data = await client.download(parts, (("version", str(built.version)),), limit)
    if len(data) > limit:
        raise _too_large()
    if type(size) is int and len(data) != size:
        raise ConfluenceCloudError("malformed")  # not the file, say a sign-in page
    return _item(config, body, built, data, media_type(body.get("mediaType")), at)
