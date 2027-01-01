"""``fetch`` for Confluence (M06-2 decisions 9 and 10): one page, blog post or attachment.

The item is read with the platform clock taken before the read (``fetched_at``).

- **Pages and blog posts:** the content is exactly the ``body.storage`` value of the current
  version, UTF-8 encoded, as ``text/html; charset=utf-8``. A rendered body (``view``,
  ``export_view``, ``styled_view``, ``anonymous_export_view``, ``editor``) is never asked for or
  used: it expands macros such as include under the service account's rights. A response without
  a storage body raises; it never falls back.
- **Attachments:** the bytes of the attachment's accepted ``_links.download`` reference
  (:func:`items_policy.download_path`), requested on the base origin with no ``Accept`` header;
  any other link raises before a download is asked. An HTML answer for an attachment that is
  not HTML (a sign-in page, for one) is the error ``attachment_type`` of this item and nothing of
  it is kept (:func:`items_policy.page_for_file`). It is no refused sign-in: one page may answer
  one file only, and the read of the item, with the same credential, has just been answered.
- **Gone:** a 404 or 410 on the item's own read, a status other than ``current``, a type other
  than the one its id names, and a space that is not configured (moved out), or for an
  attachment a container that fails discover's rule. Content above ``max_item_bytes`` is
  ``ItemTooLarge``. Canonical links are built from ``base_url`` only.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from datetime import datetime

from brain.connectors.confluence.client import Client
from brain.connectors.confluence.config import ConfluenceConfig
from brain.connectors.confluence.errors import ConfluenceError
from brain.connectors.confluence.items import INVALID_DOWNLOAD, Built, Skip, as_dict, build
from brain.connectors.confluence.items_policy import (
    CONTAINER_TYPES,
    PAGE_MEDIA_TYPE,
    attachment_id,
    attachments_url,
    content_id,
    page_for_file,
    page_url,
)
from brain.core.connector_api import FetchedItem, ItemGone, ItemRef, ItemTooLarge, SeenItem

Clock = Callable[[], datetime]
PAGE_EXPAND = "body.storage,version,space"
ATTACHMENT_EXPAND = "version,space,container,container.space"


def _gone() -> ItemGone:
    return ItemGone("the Confluence item is gone or no longer synced")


def _too_large(built: Built, url: str) -> ItemTooLarge:
    """The refusal, with the name the metadata of this call gave (M12-117)."""
    seen = SeenItem(built.external_id, built.path, built.revision, built.title, url)
    return ItemTooLarge("the Confluence item is larger than the limit", seen=seen)


def _built(body: object, ident: str, config: ConfluenceConfig, kinds: tuple[str, ...]) -> Built:
    built = build(body, config.spaces, kinds, config.context)
    if built is None:
        raise _gone()
    if type(built) is Skip:
        raise ConfluenceError("download" if built.reason == INVALID_DOWNLOAD else "malformed")
    assert type(built) is Built
    if built.external_id != ident:
        raise _gone()
    return built


def _storage(body: object) -> bytes:
    storage = as_dict(as_dict(as_dict(body).get("body")).get("storage"))
    value = storage.get("value")
    if type(value) is not str or storage.get("representation", "storage") != "storage":
        raise ConfluenceError("malformed")
    failed = False
    try:
        return value.encode("utf-8")
    except UnicodeEncodeError:
        failed = True
    assert failed
    raise ConfluenceError("malformed")


def _item(built: Built, data: bytes, media: str, url: str, at: datetime) -> FetchedItem:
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
    client: Client, config: ConfluenceConfig, ref: ItemRef, clock: Clock, limit: int
) -> FetchedItem:
    ident = content_id(ref.external_id)
    at = clock()
    if ident is not None:
        body = await client.get(("content", ident), (("expand", PAGE_EXPAND),), item=True)
        built = _built(body, ident, config, CONTAINER_TYPES)
        data = _storage(body)
        url = page_url(config.base_url, ident)
        if len(data) > limit:
            raise _too_large(built, url)
        return _item(built, data, PAGE_MEDIA_TYPE, url, at)
    ident = attachment_id(ref.external_id)
    if ident is None:
        raise ConfluenceError("ref")
    body = await client.get(("content", ident), (("expand", ATTACHMENT_EXPAND),), item=True)
    built = _built(body, ident, config, ("attachment",))
    assert built.download is not None
    assert built.container_id is not None
    url = attachments_url(config.base_url, built.container_id)
    found: tuple[bytes, str | None] | None = None
    # Over the transport's bound ``found`` stays None: the metadata is read all the same.
    with suppress(ItemTooLarge):
        found = await client.download(built.download, limit)
    if found is None or len(found[0]) > limit:
        raise _too_large(built, url)
    file, answered = found
    if page_for_file(built.media_type, answered):
        raise ConfluenceError("attachment_type")
    return _item(built, file, built.media_type, url, at)
