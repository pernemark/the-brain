"""``PermissionEvidence``: an item's effective permission as a connector read it (spec 5, D5).

Evidence is a set of principals and the time it was read. It is not a decision: only
``brain.permissions`` decides who may see content, from evidence the catalog stored. This module
has no default and no fallback: there is no evidence without principals and ``read_at`` given
explicitly, a connector that cannot establish evidence raises ``PermissionUnknown``, and nothing
here turns an error or a missing value into ``public``. An empty set of principals means nobody.

Refused on construction (``InvalidPrincipal``/``InvalidValue``, fixed text): a principal that does
not parse (``brain.core.principals``, empty strings included), a principal in a reserved platform
namespace (``service``, ``user``), a bare string in place of a sequence, a naive or future
``read_at``. Principals outside the connector's own ``principal_namespaces`` plus ``public`` are
refused by :func:`check_namespaces`, which the registry applies to every connector it hands out.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from brain.core.connector_errors import ContractViolation, InvalidValue
from brain.core.connector_fields import aware
from brain.core.exact_types import is_exactly
from brain.core.principals import PUBLIC, RESERVED_NAMESPACES, InvalidPrincipal, Principal

# Namespaces a connector may never emit: the platform's own. `public` is the bare principal.
PLATFORM_NAMESPACES = RESERVED_NAMESPACES - {PUBLIC}


def _principal(value: object) -> Principal:
    # A given Principal is parsed again from its string: its fields could have been altered.
    raw = value.value if type(value) is Principal else value
    principal = Principal(raw)  # type: ignore[arg-type]  # Principal refuses a non-string
    if principal.namespace in PLATFORM_NAMESPACES:
        raise InvalidPrincipal("a connector may not report a principal in a reserved namespace")
    return principal


@dataclass(frozen=True, init=False)
class PermissionEvidence:
    """Principals that may read an item, as read at ``read_at``. ``repr`` hides the principals."""

    principals: frozenset[Principal]
    read_at: datetime
    # True: whoever the evidence names could read the item, by everything the source asks for, at
    # one and the same moment of the reading ``read_at`` belongs to, not before its first request
    # and not after its last; the moment may differ between names. A connector sets it only where
    # that follows from how it read (one answer of the source, or what was read first confirmed
    # after what was read last): two requests close together are not one moment. Not said, it is
    # False, which is only slower (``docs/work/M12-99.md`` decision 9). No class default: a
    # deleted field is refused, never False.
    at_one_moment: bool

    def __init__(
        self,
        principals: Iterable[str | Principal],
        read_at: datetime,
        *,
        at_one_moment: bool = False,
    ) -> None:
        if not is_exactly(principals, frozenset, set, tuple, list):  # never an ABC isinstance
            raise InvalidValue("principals must be a collection of principals, not a string")
        parsed = frozenset(_principal(value) for value in principals)
        read_at = aware(read_at, "read_at")  # a new stdlib UTC datetime, never the connector's
        if read_at > datetime.now(UTC):
            raise InvalidValue("read_at must not be in the future")
        if type(at_one_moment) is not bool:
            raise InvalidValue("at_one_moment must be a bool")
        object.__setattr__(self, "principals", parsed)
        object.__setattr__(self, "read_at", read_at)
        object.__setattr__(self, "at_one_moment", at_one_moment)

    def principal_strings(self) -> list[str]:
        """The principals as sorted strings, as the catalog stores them."""
        return sorted(principal.value for principal in self.principals)

    def __repr__(self) -> str:
        return f"<PermissionEvidence {len(self.principals)} principals>"


def check_namespaces(evidence: PermissionEvidence, namespaces: frozenset[str]) -> None:
    """Raise :class:`ContractViolation` unless every principal is ``public`` or in ``namespaces``.

    A web connector reporting ``github:team/x`` is spoofing another source's principals; the
    evidence is discarded whole, never filtered down to the allowed part.
    """
    for principal in evidence.principals:
        if principal.namespace in PLATFORM_NAMESPACES:
            raise ContractViolation("evidence holds a principal in a reserved namespace")
        if not principal.is_public and principal.namespace not in namespaces:
            raise ContractViolation("evidence holds a principal outside the connector's namespaces")
