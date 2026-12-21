"""Evidence rules of the contract test kit (``brain.testing.connector_contract``).

Written independently of ``PermissionEvidence``'s own validation, so evidence altered after
construction (``object.__setattr__``) is still caught.
"""

from __future__ import annotations

from datetime import UTC, datetime

from brain.core.connector_api import PermissionEvidence, Principal, parse_principal
from brain.core.principals import RESERVED_NAMESPACES
from brain.core.utc_times import to_utc


class ContractFailure(AssertionError):
    """A connector broke a contract rule. ``rule`` names it; the message starts with it."""

    def __init__(self, rule: str, detail: str) -> None:
        super().__init__(f"[{rule}] {detail}")
        self.rule = rule


def check_evidence(
    evidence: object,
    external_id: str,
    namespaces: frozenset[str],
    expected: frozenset[str] | None,
    *,
    denied: bool,
) -> None:
    """Raise :class:`ContractFailure` unless ``evidence`` is valid evidence for this item.

    Rules: ``evidence-valid`` (type, principals), ``evidence-read-at`` (exactly a ``datetime``,
    aware, not in the future), ``namespaces``, ``denied-not-public`` (an item the source denies
    the platform is never reported ``public``), ``evidence-current`` (equal to ``expected``).
    Messages name the external id, never a principal.
    """
    if type(evidence) is not PermissionEvidence:
        raise ContractFailure("evidence-valid", f"{external_id!r} gave no PermissionEvidence")
    # Normalised first: nothing is ever called on a tzinfo that is not the stdlib's own.
    read_at = to_utc(evidence.read_at)
    if read_at is None:
        raise ContractFailure(
            "evidence-read-at", f"{external_id!r}: read_at is naive or not a stdlib UTC datetime"
        )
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
        if not parsed.is_public and parsed.namespace not in namespaces:
            raise ContractFailure(
                "namespaces", f"{external_id!r}: a principal outside the connector's namespaces"
            )
        values.add(parsed.value)
    if denied and any(Principal(value).is_public for value in values):
        raise ContractFailure(
            "denied-not-public", f"{external_id!r} is denied at the source but reported public"
        )
    if expected is not None and values != set(expected):
        raise ContractFailure(
            "evidence-current", f"{external_id!r}: evidence differs from the source's"
        )
