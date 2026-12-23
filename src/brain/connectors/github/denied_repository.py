"""A repository the listing holds while its own record cannot be read (``docs/work/M05-23.md``
decisions 1 and 3, amending ``docs/work/M05-19.md`` decision 1).

:func:`raise_unreadable` is asked after something of the repository failed, and only then. It reads
at most three objects, and what they say decides:

1. ``GET /repositories/{id}``, unless the failure is that read's own 403: 404 or 410 is
   :class:`RepositoryGone`; anything but a 403 decides nothing;
2. ``GET /orgs/{login}`` of the configured organisation that owns it, which must pass
   ``check_organisation``: the API still answers this credential;
3. ``GET /repositories/{id}`` again: 403 is :class:`RepositoryDenied`, 404 or 410
   :class:`RepositoryGone`.

When nothing is decided it returns, and the caller raises the error it already has. A rate limit
met by read 2 or 3 is raised. A 403 has other causes than a denied repository (a rate limit without
headers, a credential that lost its access), and three reads cannot exclude them all. So what
follows from the answer only ever hides: nothing is deleted, and no evidence is given.

:func:`held_items` is what ``discover`` lists of a denied repository: each live item the catalog
holds of it, ``skipped`` at its stored path. It names no source revision, so reconcile writes no
revision, and ``permissions()`` gives no evidence (``unknown_policy.NO_REVISION``, and for the
repository item ``CHANGED``) even when the repository answers again by then: the item was not read
again, and its text may be older than the access that would be read now.
"""

from __future__ import annotations

import logging
from typing import Literal

from brain.connectors.github import repository_policy as repos
from brain.connectors.github import rest_errors
from brain.connectors.github.inventory import RestApi, check_organisation
from brain.connectors.github.sync_config_policy import Organisation
from brain.connectors.github.sync_errors import RepositoryDenied, RepositoryGone
from brain.core.connector_api import (
    MAX_KNOWN_PAGE,
    DiscoveredItem,
    ItemDenied,
    ItemGone,
    ItemRef,
    KnownItem,
    KnownItems,
    RateLimited,
    Source,
)

logger = logging.getLogger("brain.connectors.github")
DENIED = "github repositories are denied"
REASON = "repository_denied"
RATE_LIMITS = (rest_errors.RateLimited, RateLimited)  # the client's own class, until M05-21


async def _record(client: RestApi, repository_id: int) -> Literal["gone", "denied"] | None:
    """What one read of the record says; None for every answer that decides nothing."""
    try:
        await client.get_object(("repositories", repository_id))
    except ItemGone:
        return "gone"
    except ItemDenied:
        return "denied"
    except RATE_LIMITS:
        raise
    except Exception:
        return None
    return None


async def _first(client: RestApi, repository_id: int) -> Literal["gone", "denied"] | None:
    """:func:`_record`, where a rate limit decides nothing (``docs/work/M05-19.md`` criterion 6)."""
    try:
        return await _record(client, repository_id)
    except RATE_LIMITS:
        return None


async def _answers(client: RestApi, organisation: Organisation) -> bool:
    try:
        await check_organisation(client, organisation)
    except RATE_LIMITS:
        raise
    except Exception:
        return False
    return True


async def raise_unreadable(
    client: RestApi,
    organisation: Organisation | None,
    repository_id: int,
    *,
    denied: bool = False,
) -> None:
    """Raise what the repository's record says, or return (module docstring). ``denied``: the
    failure is the record's own 403."""
    said = "denied" if denied else await _first(client, repository_id)
    if said == "denied":
        if organisation is None or not await _answers(client, organisation):
            return
        said = await _record(client, repository_id)
        if said == "denied":
            raise RepositoryDenied()
    if said == "gone":
        raise RepositoryGone()


async def held_items(known: KnownItems, repository_id: int) -> list[DiscoveredItem]:
    """The live items the catalog holds of the repository, each once (module docstring). A view
    that cannot answer raises."""
    collection = repos.external_id(repository_id)
    under = f"{collection}/"  # with its "/": never those of another id that starts alike
    own = (await known.lookup([collection])).get(collection)
    found: list[KnownItem] = [] if own is None or own.deleted else [own]
    after = under
    while page := await known.live_after(after, MAX_KNOWN_PAGE):
        inside = [entry for entry in page if entry.external_id.startswith(under)]
        found += inside
        if len(inside) < len(page):
            break  # ids are in code-point order, so none of the repository follows
        after = page[-1].external_id
    return [
        DiscoveredItem(ItemRef(entry.external_id, entry.path), collection, "skipped", REASON)
        for entry in found
    ]


def log_denied(source: Source, count: int) -> None:
    """The one warning of a ``discover`` that met ``count`` denied repositories: it names none."""
    logger.warning(DENIED, extra={"fields": {"source_id": str(source.id), "count": count}})
