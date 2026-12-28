"""Evidence rules of the contract test kit (``brain.testing.connector_contract``).

Written independently of ``PermissionEvidence``'s own validation, so evidence altered after
construction (``object.__setattr__``, ``object.__delattr__``) is still caught.
"""

from __future__ import annotations

from datetime import UTC, datetime

from brain.core.connector_api import PermissionEvidence, Principal, parse_principal
from brain.core.principals import RESERVED_NAMESPACES
from brain.core.utc_times import to_utc
from brain.testing.connector_contract_failure import VALUE_TYPE, ContractFailure, read

__all__ = ["ContractFailure", "check_evidence", "principals_of"]

_UNREADABLE = object()


def _members(container: object) -> object:
    """The members of ``container`` as a tuple, or a marker if iterating it raises."""
    try:
        return tuple(container)  # type: ignore[arg-type]  # any object: refused if it fails
    except Exception:
        return _UNREADABLE


def _parsed(raw: object) -> Principal | None:
    """``raw`` parsed as a principal, or None; the parse error is never kept as a context."""
    try:
        return parse_principal(raw)  # type: ignore[arg-type]  # refused unless exactly a str
    except (TypeError, ValueError):
        return None


def principals_of(evidence: PermissionEvidence, label: str) -> tuple[Principal, ...]:
    """``evidence.principals``: exactly a ``frozenset`` whose members are exactly ``Principal``.

    The members are read first, inside a guard, so a container whose iteration raises is the
    named rule too; the error is raised outside the ``except`` block. Rule ``value-type``.
    """
    container = read(evidence, "principals", f"principals of {label}")
    members = _members(container)
    if members is _UNREADABLE:
        raise ContractFailure(VALUE_TYPE, f"principals of {label} cannot be read")
    if type(container) is not frozenset or type(members) is not tuple:
        raise ContractFailure(VALUE_TYPE, f"principals of {label} are not exactly a frozenset")
    for member in members:
        if type(member) is not Principal:
            raise ContractFailure(VALUE_TYPE, f"a principal of {label} is not exactly a Principal")
    return members


def check_evidence(
    evidence: object,
    label: str,
    namespaces: frozenset[str],
    expected: frozenset[str] | None,
    *,
    denied: bool,
) -> frozenset[str]:
    """Raise :class:`ContractFailure` unless ``evidence`` is valid evidence for this item.

    Rules: ``evidence-valid`` (type, principals), ``value-type`` (exact types of the principals
    and their container, fields present), ``evidence-read-at`` (exactly a ``datetime``, aware, not
    in the future), ``namespaces``, ``denied-not-public`` (an item the source denies the platform
    is never reported ``public``), ``evidence-current`` (equal to ``expected``). Messages name the
    item by ``label`` (the kit's own text), never a principal. Returns the principals.
    """
    if type(evidence) is not PermissionEvidence:
        raise ContractFailure("evidence-valid", f"{label} gave no PermissionEvidence")
    principals = principals_of(evidence, label)
    if type(read(evidence, "at_one_moment", f"at_one_moment of {label}")) is not bool:
        raise ContractFailure(VALUE_TYPE, f"at_one_moment of {label} is not exactly a bool")
    # Normalised first: nothing is ever called on a tzinfo that is not the stdlib's own.
    read_at = to_utc(read(evidence, "read_at", f"read_at of {label}"))
    if read_at is None:
        raise ContractFailure(
            "evidence-read-at", f"{label}: read_at is naive or not a stdlib UTC datetime"
        )
    if read_at > datetime.now(UTC):
        raise ContractFailure("evidence-read-at", f"{label}: read_at is in the future")
    values: set[str] = set()
    for principal in principals:
        parsed = _parsed(read(principal, "value", f"a principal of {label}"))
        if parsed is None:
            raise ContractFailure("evidence-valid", f"{label}: a principal is invalid")
        if parsed.namespace in RESERVED_NAMESPACES and not parsed.is_public:
            raise ContractFailure("namespaces", f"{label}: a reserved namespace")
        if not parsed.is_public and parsed.namespace not in namespaces:
            raise ContractFailure(
                "namespaces", f"{label}: a principal outside the connector's namespaces"
            )
        values.add(parsed.value)
    if denied and any(Principal(value).is_public for value in values):
        raise ContractFailure(
            "denied-not-public", f"{label} is denied at the source but reported public"
        )
    if expected is not None and values != set(expected):
        raise ContractFailure("evidence-current", f"{label}: evidence differs from the source's")
    return frozenset(values)
