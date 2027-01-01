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

A message holds no text a connector chooses: never an exception's class name, text or ``repr``,
and an external id only if the scenario itself names it (:meth:`Checks.label`). It names the
rule, the scenario's id and the class the kit expected.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import TYPE_CHECKING

from brain.core.connector_api import (
    Change,
    Connector,
    ConnectorError,
    FetchedItem,
    ItemDenied,
    ItemGone,
    ItemRef,
    ItemTooLarge,
    PermissionUnknown,
    Source,
)
from brain.core.principals import RESERVED_NAMESPACES, is_name
from brain.testing import connector_contract_values as values
from brain.testing.connector_contract_evidence import ContractFailure, check_evidence
from brain.testing.connector_contract_known import KitView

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

    def __init__(
        self,
        source: Source,
        namespaces: frozenset[str],
        named: frozenset[str] = frozenset(),
        view: KitView | None = None,
    ) -> None:
        self.source = source
        self.view = view or KitView()  # told what ``permissions`` answers, as the catalog is
        self.namespaces = namespaces
        self.named = named  # the external ids the scenario itself names
        self.keys_seen: dict[str, set[str]] = {}
        self.last_kind: dict[str, str] = {}
        self.revisions: dict[tuple[str, str], str] = {}
        self.collections_named: dict[str, str] = {}  # collection id -> an item that named it
        self.collection_of: dict[str, str | None] = {}  # item -> its last non-deleted collection
        self.ref_of: dict[str, ItemRef] = {}  # item -> its last non-deleted ref
        self.fetched = 0
        self.evidence = 0
        self.permission_unknown = 0
        self.too_large = 0

    def label(self, external_id: str) -> str:
        """``external_id`` quoted if the scenario names it; else fixed text (connector-chosen)."""
        if external_id in self.named:  # exactly a str (rule value-type): no connector code runs
            return repr(external_id)
        return "an item the scenario does not name"

    def left_deleted(self) -> int:
        """Items whose last reported change is ``deleted``."""
        return sum(1 for kind in self.last_kind.values() if kind == "deleted")

    def deleted_expected(self, step: Step, last: dict[str, Change]) -> None:
        """Rule ``deleted-expected``: a step's last change ``deleted`` is one the step expects."""
        for external_id, change in sorted(last.items()):
            if change.kind == "deleted" and step.expect.get(external_id) != "deleted":
                raise ContractFailure(
                    "deleted-expected",
                    f"step {step.name!r}: {self.label(external_id)} was reported deleted, "
                    "which the step does not expect",
                )

    def keys(self, changes: Sequence[Change]) -> None:
        for change in changes:
            external_id = change.external_id
            seen = self.keys_seen.setdefault(external_id, set())
            if change.change_key in seen:
                raise ContractFailure(
                    "key-unique", f"two events on {self.label(external_id)} share a key"
                )
            seen.add(change.change_key)
            if self.last_kind.get(external_id) == "deleted" and change.kind in (
                "changed",
                "renamed",
            ):
                raise ContractFailure(
                    "recreate-added",
                    f"{self.label(external_id)} came back after deletion as {change.kind}",
                )
            self.last_kind[external_id] = change.kind
            if change.kind != "deleted":
                self.collection_of[external_id] = change.collection_id
                self.ref_of[external_id] = change.ref
                if change.collection_id is not None:
                    self.collections_named.setdefault(change.collection_id, external_id)

    def _gone(self, call: str, external_id: str) -> None:
        """``ItemGone`` was raised: acceptable only for an item last reported deleted."""
        if self.last_kind.get(external_id) != "deleted":
            raise ContractFailure(
                "live-not-gone", f"{call} of live {self.label(external_id)} raised ItemGone"
            )

    async def item(self, connector: Connector, step: Step, change: Change) -> FetchedItem | None:
        if change.kind == "deleted":
            await self._deleted(connector, step, change.ref)
            await self.permissions(connector, step, change.ref, deleted=True)
            return None
        item = await self.fetch(connector, step, change.ref)
        await self.permissions(connector, step, change.ref, deleted=False)
        return item

    async def stated(self, connector: Connector, step: Step, external_id: str) -> None:
        """Evidence the step states for an item it does not report: read with the item's last
        reported ref, as the engine holds it, or the bare id if it was never reported."""
        ref = self.ref_of.get(external_id) or ItemRef(external_id)
        await self.permissions(connector, step, ref, deleted=False)

    async def _deleted(self, connector: Connector, step: Step, ref: ItemRef) -> None:
        """Rule ``deleted-not-present``: ``fetch`` raises ``ItemGone``, or ``ItemDenied`` where
        this step lists the id in ``denied``."""
        label = self.label(ref.external_id)
        accepted: tuple[type[ConnectorError], ...] = (ItemGone,)
        names = "ItemGone"
        if ref.external_id in step.denied:
            accepted, names = (ItemGone, ItemDenied), "ItemGone or ItemDenied"
        try:
            await connector.fetch(self.source, ref)
        except accepted:
            return
        except Exception:
            raise ContractFailure(
                "deleted-not-present",
                f"fetch of deleted {label} raised an exception other than {names}",
            ) from None
        raise ContractFailure("deleted-not-present", f"deleted {label} was fetched as present")

    async def _too_large(self, connector: Connector, ref: ItemRef) -> None:
        """Rule ``too-large``: for an id the step lists in ``too_large``, ``fetch`` raises
        ``ItemTooLarge``; a returned item or any other exception fails."""
        try:
            await connector.fetch(self.source, ref)
        except ItemTooLarge:
            self.too_large += 1
            return
        except Exception:
            pass  # raised below, outside this block
        raise ContractFailure(
            "too-large", f"fetch of {self.label(ref.external_id)} did not raise ItemTooLarge"
        )

    async def fetch(self, connector: Connector, step: Step, ref: ItemRef) -> FetchedItem | None:
        """The item as fetched and checked; None where the step scripts a failure."""
        external_id = ref.external_id
        if external_id in step.too_large:
            await self._too_large(connector, ref)
            return None
        label = self.label(external_id)
        try:
            item = await connector.fetch(self.source, ref)
        except ItemTooLarge:
            if external_id in step.failing:
                return None
            raise ContractFailure(
                "fetch", f"{label} raised ItemTooLarge, which the step does not script"
            ) from None
        except ItemGone:
            self._gone("fetch", external_id)
            return None
        except ItemDenied:
            if external_id in step.denied:
                return None
            raise ContractFailure("fetch", f"{label} raised ItemDenied") from None
        except ConnectorError:
            if external_id in step.failing:
                return None
            raise ContractFailure(
                "fetch", f"{label} raised a ConnectorError the step does not script"
            ) from None
        except Exception:
            raise ContractFailure(
                "fetch", f"{label} raised an exception that is not a ConnectorError"
            ) from None
        return self._fetched(item, external_id)

    def _fetched(self, item: object, external_id: str) -> FetchedItem:
        if type(item) is not FetchedItem:
            raise ContractFailure("fetch", f"{self.label(external_id)} gave no FetchedItem")
        values.fetched(item)
        values.fetched_text(item, self.named)
        if type(item.ref) is not ItemRef or item.ref.external_id != external_id:
            raise ContractFailure(
                "fetch-ref", f"fetch of {self.label(external_id)} returned another ref"
            )
        revision = item.source_revision
        if type(revision) is not str or not revision.strip():
            raise ContractFailure(
                "fetch-revision", f"{self.label(external_id)} has no source revision"
            )
        if type(item.content) is not bytes or (
            item.content_hash != hashlib.sha256(item.content).hexdigest()
        ):
            raise ContractFailure(
                "content-hash", f"{self.label(external_id)} has a wrong content hash"
            )
        if item.untrusted is not True:
            raise ContractFailure("untrusted", f"{self.label(external_id)} is not marked untrusted")
        known = self.revisions.setdefault((external_id, revision), item.content_hash)
        if known != item.content_hash:
            raise ContractFailure(
                "revision-immutable",
                f"one revision of {self.label(external_id)} names two contents",
            )
        self.fetched += 1
        return item

    async def permissions(
        self, connector: Connector, step: Step, ref: ItemRef, *, deleted: bool
    ) -> None:
        external_id = ref.external_id
        label = self.label(external_id)
        try:
            evidence = await connector.permissions(self.source, ref)
        except PermissionUnknown:
            if external_id in step.principals and external_id not in step.unknown:
                # The step states this item's principals: unknown is no way to skip them.
                raise ContractFailure(
                    "evidence-current",
                    f"{label} raised PermissionUnknown where the step states its evidence",
                ) from None
            self.permission_unknown += 1
            self.view.answered(external_id, ())
            return
        except ItemGone:
            self._gone("permissions", external_id)
            return
        except ItemDenied:
            if external_id in step.denied:
                self.view.answered(external_id, ())
                return
            raise ContractFailure("evidence-valid", f"{label} raised ItemDenied") from None
        except Exception:
            raise ContractFailure(
                "evidence-valid",
                f"permissions of {label} raised an exception that is not "
                "PermissionUnknown: it must return valid evidence or raise PermissionUnknown",
            ) from None
        if deleted:
            raise ContractFailure("deleted-not-present", f"deleted {label} still has evidence")
        if external_id in step.unknown:
            raise ContractFailure(
                "unknown-permission",
                f"{label} has unknown evidence but permissions returned evidence: "
                "it must raise PermissionUnknown (fail closed)",
            )
        principals = check_evidence(
            evidence,
            label,
            self.namespaces,
            step.principals.get(external_id),
            denied=external_id in step.denied,
        )
        self.evidence += 1
        self.view.answered(external_id, principals)
