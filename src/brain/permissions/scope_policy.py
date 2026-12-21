"""Entitlement and run scope (spec section 5 "Read API", M03-2 criterion 3). Pure: no I/O.

An :class:`Entitlement` is what a caller may run over at most: the sources currently enabled for
the deployment that it may use, and its principals. ``brain.permissions.evaluator`` builds it, one
function per caller kind (``user_entitlement``, ``service_entitlement``), from the enabled sources
it reads in the same call; nothing else builds one. Being entitled to a source grants no item:
visibility stays per item (``permission_policy.decide``).

:func:`intersect` narrows a requested run scope to the entitlement. It never widens: the result's
sources are a subset of both the request and the entitlement. ``None`` (no run scope given) means
the entitlement's own sources. A requested id that does not exist, names a disabled source or lies
outside the entitlement is dropped the same way, leaving no trace but ``narrowed``, so the answer
never reveals whether a source exists. An empty request or an empty entitlement gives an empty
scope, never everything.

:func:`answers_for` is the one pair check of every read surface (``views``, the index query filter,
search hit verification): they answer only for an exact :class:`EffectiveScope` and an exact
``Subject`` whose principals are the scope's. Any other pair gets the empty answer before
anything is read, so the principals a decision matches are always exactly ``scope.principals``.
"""

from __future__ import annotations

from collections.abc import Set
from dataclasses import dataclass
from uuid import UUID

from brain.core.principals import Principal, Subject


class InvalidScope(ValueError):
    """A run scope or an entitlement is not made of the expected values. Fixed text."""


def _source_ids(values: object) -> frozenset[UUID]:
    if not isinstance(values, Set) or any(type(value) is not UUID for value in values):
        raise InvalidScope("sources must be a set of UUIDs")
    return frozenset(values)


def _principals(values: object) -> frozenset[Principal]:
    if not isinstance(values, Set) or any(type(value) is not Principal for value in values):
        raise InvalidScope("principals must be a set of Principal values")
    return frozenset(values)


@dataclass(frozen=True)
class Entitlement:
    """The enabled sources a caller may use and the principals it holds.

    With no principals there are no sources: an entitlement without principals is empty.
    """

    sources: frozenset[UUID]
    principals: frozenset[Principal]

    def __post_init__(self) -> None:
        principals = _principals(self.principals)
        sources = _source_ids(self.sources)
        object.__setattr__(self, "sources", sources if principals else frozenset())
        object.__setattr__(self, "principals", principals)

    def __repr__(self) -> str:
        return f"<Entitlement {len(self.sources)} sources {len(self.principals)} principals>"


EMPTY_ENTITLEMENT = Entitlement(frozenset(), frozenset())


@dataclass(frozen=True)
class EffectiveScope:
    """The sources a run covers and the principals it acts with.

    ``narrowed`` is True when a requested source was dropped (the D4 ``scope_incomplete`` warning).
    """

    sources: frozenset[UUID]
    principals: frozenset[Principal]
    narrowed: bool

    def __post_init__(self) -> None:
        object.__setattr__(self, "sources", _source_ids(self.sources))
        object.__setattr__(self, "principals", _principals(self.principals))
        if type(self.narrowed) is not bool:
            raise InvalidScope("narrowed must be a bool")

    def __repr__(self) -> str:
        return f"<EffectiveScope {len(self.sources)} sources narrowed={self.narrowed}>"


def intersect(run_scope: Set[UUID] | None, entitlement: Entitlement) -> EffectiveScope:
    """The requested sources that are also in ``entitlement``, with its principals.

    ``None`` means the entitlement's own sources. Raises :class:`InvalidScope` for anything that is
    not a set of UUIDs or not an :class:`Entitlement`, never a wider scope.
    """
    if type(entitlement) is not Entitlement:
        raise InvalidScope("an entitlement is required")
    if run_scope is None:
        return EffectiveScope(entitlement.sources, entitlement.principals, narrowed=False)
    requested = _source_ids(run_scope)
    kept = requested & entitlement.sources
    return EffectiveScope(kept, entitlement.principals, narrowed=kept != requested)


def answers_for(subject: object, scope: object) -> bool:
    """Whether a read surface answers for this pair: an exact :class:`EffectiveScope` and an exact
    ``Subject`` with ``scope.principals == subject.principals``. Never raises."""
    return (
        type(scope) is EffectiveScope
        and type(subject) is Subject
        and scope.principals == subject.principals
    )
