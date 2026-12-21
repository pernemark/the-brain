"""The per-item rules of the contract test kit (``brain.testing.connector_contract``).

These checks are written independently of the core's own validation: a connector that bypasses a
value type's constructor (``object.__setattr__``, ``object.__new__``) is still caught here.

``ItemGone`` is the answer for a gone item only: for an item whose last reported change is not
``deleted`` (an item never reported counts as live), it is a failure (``live-not-gone``), so a
connector cannot pass by answering ``ItemGone`` for everything. That holds for every fetch and
permissions call, including those for items ``discover`` lists and items whose evidence a step
states. Separately, ``discover`` may not list (as ``available`` or ``skipped``) an item whose last
reported change is ``deleted`` (``discover-live``); an item re-created afterwards (``added`` after
``deleted``) is live again. For an item both report, ``discover`` and the item's last
non-``deleted`` change name the same collection (``collection-agree``).
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import TYPE_CHECKING

from brain.core.connector_api import (
    Change,
    Connector,
    ConnectorError,
    Discovery,
    FetchedItem,
    ItemDenied,
    ItemGone,
    ItemRef,
    PermissionUnknown,
    Source,
)
from brain.core.principals import RESERVED_NAMESPACES, is_name
from brain.testing import connector_contract_values as values
from brain.testing.connector_contract_evidence import ContractFailure, check_evidence

if TYPE_CHECKING:
    from brain.testing.connector_contract import Step

__all__ = ["Checks", "ContractFailure", "declared"]


def declared(connector: Connector) -> frozenset[str]:
    namespaces = connector.principal_namespaces
    if type(namespaces) is not frozenset or not all(is_name(n) for n in namespaces):
        raise ContractFailure("namespaces-declared", "principal_namespaces must be valid names")
    if namespaces & RESERVED_NAMESPACES:
        raise ContractFailure("namespaces-declared", "a reserved namespace is declared")
    return namespaces


class Checks:
    """State carried across steps: keys seen, last kind per item, revisions, collections named."""

    def __init__(self, source: Source, namespaces: frozenset[str]) -> None:
        self.source = source
        self.namespaces = namespaces
        self.keys_seen: dict[str, set[str]] = {}
        self.last_kind: dict[str, str] = {}
        self.revisions: dict[tuple[str, str], str] = {}
        self.collections_named: dict[str, str] = {}  # collection id -> an item that named it
        self.collection_of: dict[str, str | None] = {}  # item -> its last non-deleted collection
        self.fetched = 0
        self.evidence = 0
        self.permission_unknown = 0

    def keys(self, changes: Sequence[Change]) -> None:
        for change in changes:
            external_id = change.external_id
            seen = self.keys_seen.setdefault(external_id, set())
            if change.change_key in seen:
                raise ContractFailure("key-unique", f"two events on {external_id!r} share a key")
            seen.add(change.change_key)
            if self.last_kind.get(external_id) == "deleted" and change.kind in (
                "changed",
                "renamed",
            ):
                raise ContractFailure(
                    "recreate-added", f"{external_id!r} came back after deletion as {change.kind}"
                )
            self.last_kind[external_id] = change.kind
            if change.kind != "deleted":
                self.collection_of[external_id] = change.collection_id
                if change.collection_id is not None:
                    self.collections_named.setdefault(change.collection_id, external_id)

    def _gone(self, call: str, external_id: str) -> None:
        """``ItemGone`` was raised: acceptable only for an item last reported deleted."""
        if self.last_kind.get(external_id) != "deleted":
            raise ContractFailure(
                "live-not-gone", f"{call} of live {external_id!r} raised ItemGone"
            )

    async def item(self, connector: Connector, step: Step, change: Change) -> None:
        if change.kind == "deleted":
            await self._deleted(connector, change.ref)
            await self.permissions(connector, step, change.external_id, deleted=True)
            return
        await self.fetch(connector, step, change.ref)
        await self.permissions(connector, step, change.external_id, deleted=False)

    async def _deleted(self, connector: Connector, ref: ItemRef) -> None:
        try:
            await connector.fetch(self.source, ref)
        except ItemGone:
            return
        except Exception as error:
            raise ContractFailure(
                "deleted-not-present",
                f"fetch of deleted {ref.external_id!r} raised {type(error).__name__}, not ItemGone",
            ) from None
        raise ContractFailure(
            "deleted-not-present", f"deleted {ref.external_id!r} was fetched as present"
        )

    async def fetch(self, connector: Connector, step: Step, ref: ItemRef) -> None:
        external_id = ref.external_id
        try:
            item = await connector.fetch(self.source, ref)
        except ItemGone:
            self._gone("fetch", external_id)
            return
        except ItemDenied:
            if external_id in step.denied:
                return
            raise ContractFailure("fetch", f"{external_id!r} raised ItemDenied") from None
        except ConnectorError as error:
            if external_id in step.failing:
                return
            raise ContractFailure(
                "fetch", f"{external_id!r} raised {type(error).__name__}"
            ) from None
        except Exception as error:
            raise ContractFailure(
                "fetch", f"{external_id!r} raised {type(error).__name__}"
            ) from None
        self._fetched(item, external_id)

    def _fetched(self, item: object, external_id: str) -> None:
        if type(item) is not FetchedItem:
            raise ContractFailure("fetch", f"{external_id!r} gave no FetchedItem")
        values.fetched(item)
        if type(item.ref) is not ItemRef or item.ref.external_id != external_id:
            raise ContractFailure("fetch-ref", f"fetch of {external_id!r} returned another ref")
        revision = item.source_revision
        if type(revision) is not str or not revision.strip():
            raise ContractFailure("fetch-revision", f"{external_id!r} has no source revision")
        if type(item.content) is not bytes or (
            item.content_hash != hashlib.sha256(item.content).hexdigest()
        ):
            raise ContractFailure("content-hash", f"{external_id!r} has a wrong content hash")
        if item.untrusted is not True:
            raise ContractFailure("untrusted", f"{external_id!r} is not marked untrusted")
        known = self.revisions.setdefault((external_id, revision), item.content_hash)
        if known != item.content_hash:
            raise ContractFailure(
                "revision-immutable", f"one revision of {external_id!r} names two contents"
            )
        self.fetched += 1

    async def permissions(
        self, connector: Connector, step: Step, external_id: str, *, deleted: bool
    ) -> None:
        try:
            evidence = await connector.permissions(self.source, ItemRef(external_id))
        except PermissionUnknown:
            if external_id in step.principals and external_id not in step.unknown:
                # The step states this item's principals: unknown is no way to skip them.
                raise ContractFailure(
                    "evidence-current",
                    f"{external_id!r} raised PermissionUnknown where the step states its evidence",
                ) from None
            self.permission_unknown += 1
            return
        except ItemGone:
            self._gone("permissions", external_id)
            return
        except ItemDenied:
            if external_id in step.denied:
                return
            raise ContractFailure("evidence-valid", f"{external_id!r} raised ItemDenied") from None
        except Exception as error:
            raise ContractFailure(
                "evidence-valid",
                f"permissions of {external_id!r} raised {type(error).__name__}: it must return "
                "valid evidence or raise PermissionUnknown",
            ) from None
        if deleted:
            raise ContractFailure(
                "deleted-not-present", f"deleted {external_id!r} still has evidence"
            )
        if external_id in step.unknown:
            raise ContractFailure(
                "unknown-permission",
                f"{external_id!r} has unknown evidence but permissions returned evidence: "
                "it must raise PermissionUnknown (fail closed)",
            )
        check_evidence(
            evidence,
            external_id,
            self.namespaces,
            step.principals.get(external_id),
            denied=external_id in step.denied,
        )
        self.evidence += 1

    def _listed(self, external_id: str, collection_id: str | None) -> None:
        """``discover`` lists the item: it must be live, in the collection its changes name."""
        if self.last_kind.get(external_id) == "deleted":
            raise ContractFailure(
                "discover-live", f"discover lists {external_id!r}, last reported deleted"
            )
        if external_id in self.collection_of and self.collection_of[external_id] != collection_id:
            raise ContractFailure(
                "collection-agree",
                f"discover and changes name different collections for {external_id!r}",
            )

    async def discovery(self, connector: Connector, step: Step) -> int:
        try:
            discovery = await connector.discover(self.source)
        except Exception as error:
            raise ContractFailure("discover", f"discover raised {type(error).__name__}") from None
        if type(discovery) is not Discovery:
            raise ContractFailure("discover", "discover gave no Discovery")
        values.discovery(discovery)
        ids = [item.ref.external_id for item in discovery.items]
        if len(ids) != len(set(ids)):
            raise ContractFailure("discover", "an item is discovered twice")
        collections = {collection.external_id for collection in discovery.collections}
        for collection_id, external_id in sorted(self.collections_named.items()):
            if collection_id not in collections:
                raise ContractFailure(
                    "change-collection",
                    f"a change of {external_id!r} names a collection discover does not return",
                )
        for item in discovery.items:
            path = item.ref.path
            if type(path) is not str or not path.strip():
                raise ContractFailure("discover", f"{item.ref.external_id!r} has no path")
            self._listed(item.ref.external_id, item.collection_id)
            if item.status == "available":
                await self.fetch(connector, step, item.ref)
        return len(ids)
