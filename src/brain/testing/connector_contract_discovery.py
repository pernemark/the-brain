"""The ``discover`` rules of the contract test kit (``brain.testing.connector_contract``).

``discover`` returns a ``Discovery`` with unique items, each with a path, available ones
fetchable (``discover``); it never lists an item whose last reported change is ``deleted``
(``discover-live``); for an item both report, ``discover`` and the item's last non-``deleted``
change name the same collection (``collection-agree``); and every collection a change names is
one ``discover`` returns (``change-collection``). An available item listed with a link has the
one a ``fetch`` directly after gives (``listed-link``, M12-106).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from brain.core.connector_api import Connector, Discovery
from brain.testing import connector_contract_values as values
from brain.testing.connector_contract_checks import Checks
from brain.testing.connector_contract_evidence import ContractFailure

if TYPE_CHECKING:
    from brain.testing.connector_contract import Step

__all__ = ["discovery"]


def _listed(checks: Checks, external_id: str, collection_id: str | None) -> None:
    """``discover`` lists the item: it must be live, in the collection its changes name."""
    if checks.last_kind.get(external_id) == "deleted":
        raise ContractFailure(
            "discover-live", f"discover lists {checks.label(external_id)}, last reported deleted"
        )
    if external_id in checks.collection_of and checks.collection_of[external_id] != collection_id:
        raise ContractFailure(
            "collection-agree",
            f"discover and changes name different collections for {checks.label(external_id)}",
        )


async def discovery(checks: Checks, connector: Connector, step: Step) -> int:
    """Run the ``discover`` rules with ``step`` (the last one); the number of items listed."""
    try:
        discovery = await connector.discover(checks.source)
    except Exception:
        raise ContractFailure("discover", "discover raised an exception") from None
    if type(discovery) is not Discovery:
        raise ContractFailure("discover", "discover gave no Discovery")
    values.discovery(discovery)
    values.discovery_text(discovery, checks.named)
    ids = [item.ref.external_id for item in discovery.items]
    if len(ids) != len(set(ids)):
        raise ContractFailure("discover", "an item is discovered twice")
    collections = {collection.external_id for collection in discovery.collections}
    for collection_id, external_id in sorted(checks.collections_named.items()):
        if collection_id not in collections:
            raise ContractFailure(
                "change-collection",
                f"a change of {checks.label(external_id)} names a collection discover does not "
                "return",
            )
    for item in discovery.items:
        path = item.ref.path
        if type(path) is not str or not path.strip():
            raise ContractFailure("discover", f"{checks.label(item.ref.external_id)} has no path")
        _listed(checks, item.ref.external_id, item.collection_id)
        if item.status == "available":
            fetched = await checks.fetch(connector, step, item.ref)
            link = item.canonical_url
            if fetched is not None and link is not None and link != fetched.canonical_url:
                raise ContractFailure(
                    "listed-link",
                    f"discover and fetch give {checks.label(item.ref.external_id)} two links",
                )
    return len(ids)
