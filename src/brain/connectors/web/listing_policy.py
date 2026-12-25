"""What the contract sees of a page outcome: its change, its listing, its fetched item (pure).

The table of criterion 6 of M04-4. ``change_of(outcome, epoch)``: an ``item`` is ``added`` with its
revision, path, cleaned title and collection; ``too_large`` is ``added`` under the marker revision;
a deletion outcome (duplicate, ``noindex``, redirected, gone, denied) is ``deleted``; a refused or
failed request and a host given up give no change. Every change key is
``identity_policy.change_key(kind, external_id, revision or "", epoch)``, so each pass makes new
events (decision 2), and ``added`` is used for every page that is an item, so a page that returns
after a deletion is restored.

``listing_of(outcome)``: an ``item`` is ``available`` with its revision, ``too_large`` and
``refused`` are ``skipped`` (``too_large`` under the marker revision, ``fetch_refused`` without
one), and deletion outcomes are not listed (decision 6). ``uncrawled(url, reason)`` lists a URL cut
by a budget ``skipped`` without a revision (decision 7). A ``silent`` outcome gives neither a
change nor a listing. Every id, path, key, collection and
revision comes from ``identity_policy`` or a fixed marker.
"""

from __future__ import annotations

from datetime import datetime

from brain.connectors.web import identity_policy
from brain.connectors.web.page_policy import DELETIONS, TOO_LARGE, PageOutcome
from brain.connectors.web.url_policy import WebUrl
from brain.core import connector_api


def change_of(outcome: PageOutcome, epoch: int) -> connector_api.Change | None:
    """The change of one step of pass ``epoch``, or ``None``."""
    if outcome.silent:
        return None
    url = outcome.url
    external_id = identity_policy.external_id(url)
    if outcome.kind in DELETIONS:
        key = identity_policy.change_key("deleted", external_id, "", epoch)
        return connector_api.Change("deleted", external_id, key)
    if outcome.kind not in ("item", "too_large") or outcome.revision is None:
        return None
    revision = outcome.revision
    return connector_api.Change(
        "added",
        external_id,
        identity_policy.change_key("added", external_id, revision, epoch),
        path=identity_policy.item_path(url),
        source_revision=revision,
        title=outcome.title if outcome.kind == "item" else None,
        collection_id=identity_policy.collection_of(url)[0],
    )


def _listed(
    url: WebUrl, status: str, revision: str | None, reason: str | None
) -> connector_api.DiscoveredItem:
    external_id = identity_policy.external_id(url)
    ref = connector_api.ItemRef(external_id, identity_policy.item_path(url), revision)
    collection = identity_policy.collection_of(url)[0]
    if status == "available":
        return connector_api.DiscoveredItem(ref, collection, "available")
    return connector_api.DiscoveredItem(ref, collection, "skipped", reason)


def listing_of(outcome: PageOutcome) -> connector_api.DiscoveredItem | None:
    """How ``discover`` lists one step, or ``None`` when it does not."""
    if outcome.silent:
        return None
    if outcome.kind == "item" and outcome.revision is not None:
        return _listed(outcome.url, "available", outcome.revision, None)
    if outcome.kind == "too_large":
        return _listed(outcome.url, "skipped", TOO_LARGE, "too_large")
    if outcome.kind == "refused":
        return _listed(outcome.url, "skipped", None, "fetch_refused")
    return None


def available(url: WebUrl, revision: str) -> connector_api.DiscoveredItem:
    """A page read in this run that became the item of its content (it was a duplicate)."""
    return _listed(url, "available", revision, None)


def uncrawled(url: WebUrl, reason: str) -> connector_api.DiscoveredItem:
    """A URL that was not read: ``skipped`` with that reason (a budget cut, or for a known page
    ``fetch_failed``) and no revision, so that a stored copy stays."""
    return _listed(url, "skipped", None, reason)


def fetched_item(
    url: WebUrl,
    content: bytes,
    media_type: str | None,
    title: str | None,
    fetched_at: datetime,
) -> connector_api.FetchedItem:
    """The fetched item of a readable page; the title falls back to the canonical link."""
    revision = identity_policy.revision_of(content)
    path = identity_policy.item_path(url)
    link = identity_policy.canonical_link(url)
    return connector_api.FetchedItem(
        ref=connector_api.ItemRef(identity_policy.external_id(url), path, revision),
        source_revision=revision,
        content=content,
        media_type=media_type or "application/octet-stream",
        title=title if title is not None else link,
        path=path,
        canonical_url=link,
        owner=None,
        fetched_at=fetched_at,
    )
