"""The ``discover`` rules of the contract test kit (``brain.testing.connector_contract``).

``discover`` returns a ``Discovery`` with unique items, each with a path, available ones
fetchable (``discover``); it never lists an item whose last reported change is ``deleted``
(``discover-live``); for an item both report, ``discover`` and the item's last non-``deleted``
change name the same collection (``collection-agree``); and every collection a change names is
one ``discover`` returns (``change-collection``).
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
            "discover-live", f"discover lists {external_id!r}, last reported deleted"
        )
    if external_id in checks.collection_of and checks.collection_of[external_id] != collection_id:
        raise ContractFailure(
            "collection-agree",
            f"discover and changes name different collections for {external_id!r}",
        )


async def discovery(checks: Checks, connector: Connector, step: Step) -> int:
    """Run the ``discover`` rules with ``step`` (the last one); the number of items listed."""
    try:
        discovery = await connector.discover(checks.source)
    except Exception as error:
        raise ContractFailure("discover", f"discover raised {type(error).__name__}") from None
    if type(discovery) is not Discovery:
        raise ContractFailure("discover", "discover gave no Discovery")
    values.discovery(discovery)
    ids = [item.ref.external_id for item in discovery.items]
    if len(ids) != len(set(ids)):
        raise ContractFailure("discover", "an item is discovered twice")
    collections = {collection.external_id for collection in discovery.collections}
    for collection_id, external_id in sorted(checks.collections_named.items()):
        if collection_id not in collections:
            raise ContractFailure(
                "change-collection",
                f"a change of {external_id!r} names a collection discover does not return",
            )
    for item in discovery.items:
        path = item.ref.path
        if type(path) is not str or not path.strip():
            raise ContractFailure("discover", f"{item.ref.external_id!r} has no path")
        _listed(checks, item.ref.external_id, item.collection_id)
        if item.status == "available":
            await checks.fetch(connector, step, item.ref)
    return len(ids)
