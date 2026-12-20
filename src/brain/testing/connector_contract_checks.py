"""The per-item rules of the contract test kit (``brain.testing.connector_contract``).

These checks are written independently of the core's own validation: a connector that bypasses a
value type's constructor (``object.__setattr__``, ``object.__new__``) is still caught here.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import UTC, datetime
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
    PermissionEvidence,
    PermissionUnknown,
    Principal,
    Source,
    parse_principal,
)
from brain.core.principals import RESERVED_NAMESPACES, is_name

if TYPE_CHECKING:
    from brain.testing.connector_contract import Step


class ContractFailure(AssertionError):
    """A connector broke a contract rule. ``rule`` names it; the message starts with it."""

    def __init__(self, rule: str, detail: str) -> None:
        super().__init__(f"[{rule}] {detail}")
        self.rule = rule


def declared(connector: Connector) -> frozenset[str]:
    namespaces = connector.principal_namespaces
    if type(namespaces) is not frozenset or not all(is_name(n) for n in namespaces):
        raise ContractFailure("namespaces-declared", "principal_namespaces must be valid names")
    if namespaces & RESERVED_NAMESPACES:
        raise ContractFailure("namespaces-declared", "a reserved namespace is declared")
    return namespaces


class Checks:
    """State carried across steps: keys seen, last kind per item, revisions seen."""

    def __init__(self, source: Source, namespaces: frozenset[str]) -> None:
        self.source = source
        self.namespaces = namespaces
        self.keys_seen: dict[str, set[str]] = {}
        self.last_kind: dict[str, str] = {}
        self.revisions: dict[tuple[str, str], str] = {}
        self.fetched = 0
        self.evidence = 0
        self.permission_unknown = 0

    def keys(self, changes: Sequence[Change]) -> None:
        for change in changes:
            seen = self.keys_seen.setdefault(change.external_id, set())
            if change.change_key in seen:
                raise ContractFailure(
                    "key-unique", f"two events on {change.external_id!r} share a change key"
                )
            seen.add(change.change_key)
            if self.last_kind.get(change.external_id) == "deleted" and change.kind in (
                "changed",
                "renamed",
            ):
                raise ContractFailure(
                    "recreate-added",
                    f"{change.external_id!r} came back after its deletion as {change.kind}",
                )
            self.last_kind[change.external_id] = change.kind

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
            self.permission_unknown += 1
            return
        except ItemGone:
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
        self._evidence(evidence, external_id, step)

    def _evidence(self, evidence: object, external_id: str, step: Step) -> None:
        if type(evidence) is not PermissionEvidence:
            raise ContractFailure("evidence-valid", f"{external_id!r} gave no PermissionEvidence")
        read_at = evidence.read_at
        if not isinstance(read_at, datetime) or read_at.utcoffset() is None:
            raise ContractFailure("evidence-read-at", f"{external_id!r}: read_at is naive")
        if read_at > datetime.now(UTC):
            raise ContractFailure("evidence-read-at", f"{external_id!r}: read_at is in the future")
        values: set[str] = set()
        for principal in evidence.principals:
            try:
                if type(principal) is not Principal:
                    raise TypeError
                parsed = parse_principal(principal.value)
            except (TypeError, ValueError):
                raise ContractFailure(
                    "evidence-valid", f"{external_id!r}: a principal is invalid"
                ) from None
            if parsed.namespace in RESERVED_NAMESPACES and not parsed.is_public:
                raise ContractFailure("namespaces", f"{external_id!r}: a reserved namespace")
            if not parsed.is_public and parsed.namespace not in self.namespaces:
                raise ContractFailure(
                    "namespaces", f"{external_id!r}: a principal outside the connector's namespaces"
                )
            values.add(parsed.value)
        expected = step.principals.get(external_id)
        if expected is not None and values != set(expected):
            raise ContractFailure(
                "evidence-current", f"{external_id!r}: evidence differs from the source's"
            )
        self.evidence += 1

    async def discovery(self, connector: Connector, step: Step) -> int:
        try:
            discovery = await connector.discover(self.source)
        except Exception as error:
            raise ContractFailure("discover", f"discover raised {type(error).__name__}") from None
        if type(discovery) is not Discovery:
            raise ContractFailure("discover", "discover gave no Discovery")
        ids = [item.ref.external_id for item in discovery.items]
        if len(ids) != len(set(ids)):
            raise ContractFailure("discover", "an item is discovered twice")
        for item in discovery.items:
            if item.status == "available":
                await self.fetch(connector, step, item.ref)
        return len(ids)
