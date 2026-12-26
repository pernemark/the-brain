"""The principals of permission evidence as strings: which may be stored, and whether one read names
fewer than another (pure; no I/O).

``brain.core.catalog.evidence`` stores what passes here. Nothing here interprets a principal, and no
message carries one.
"""

from __future__ import annotations

from collections.abc import Collection

from brain.core.catalog.errors import InvalidInput
from brain.core.exact_types import is_exactly
from brain.core.principals import RESERVED_NAMESPACES, InvalidPrincipal, parse_principal


def validated_principals(principals: Collection[str]) -> list[str]:
    """The single hook for the principal rules (``brain.core.principals.parse_principal``).

    Every principal must parse; one that does not raises :class:`InvalidInput` (fixed text, the
    ``InvalidPrincipal`` dropped with ``from None``) and nothing is written. A principal in a
    platform namespace (``service``, ``user``) is refused too: evidence comes from connectors,
    which may never report one. Nothing is rewritten or interpreted: the strings are stored as
    given, and a valid principal is already in its canonical form.
    """
    # Exactly a frozenset, set, tuple or list, by identity (never an ABC `isinstance`, never a
    # subclass): the object is iterated here, so its own `__iter__` must not be code of a caller.
    if not is_exactly(principals, frozenset, set, tuple, list):
        raise InvalidInput("principals must be a collection of strings")
    checked: list[str] = []
    for value in principals:
        try:
            principal = parse_principal(value)
        except InvalidPrincipal:
            raise InvalidInput("a principal is invalid") from None
        if principal.namespace in RESERVED_NAMESPACES and not principal.is_public:
            raise InvalidInput("a principal is in a reserved namespace")
        checked.append(principal.value)
    return checked


def lacks_a_principal(read: Collection[str], held: Collection[str]) -> bool:
    """Whether ``held`` has a principal that ``read`` does not. Whole strings, no meaning: also
    ``public`` is only a string here, and who sees what is not decided."""
    return not set(held) <= set(read)
