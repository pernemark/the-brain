"""The operator's local roots, as a connector checks a local path against them (M04-16).

Re-exported by ``brain.core.connector_api`` (:class:`LocalRoots`, :func:`no_local_roots`). The
operator sets the list in ``BRAIN_LOCAL_ROOTS`` (``brain.config.Settings.local_roots``); the engine
builds a :class:`LocalRoots` from it for every ``Source``, whatever its connector type
(``brain.core.engine_source``), and the contract kit and tests build one with
``brain.testing.local_roots``. A connector never constructs one (architecture rule
``local-roots-construct``): it reads ``source.local_roots``. A connector that opens a local path
taken from its configuration calls :meth:`LocalRoots.check` on it before any I/O
(``docs/work/README.md``, connector items, rule 20).

Fail closed (spec D5): the default, :func:`no_local_roots`, allows nothing, and so does an unset
``BRAIN_LOCAL_ROOTS``. The test is lexical (``brain.core.local_roots_policy``). A refusal raises
:class:`~brain.core.connector_errors.LocalRootRefused` with fixed text, and is logged once per
view with the source id only, never a path. ``repr`` and ``str`` show the number of roots only.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from uuid import UUID

from brain.core import local_roots_policy
from brain.core.connector_errors import InvalidValue, LocalRootRefused
from brain.core.exact_types import is_exactly

logger = logging.getLogger(__name__)

MAX_LOCAL_ROOTS = local_roots_policy.MAX_LOCAL_ROOTS


class LocalRoots:
    """The local roots one source may open. Read-only; build it with :func:`allowed_local_roots`."""

    __slots__ = ("_logged", "_roots", "_source_id")

    _roots: tuple[str, ...]
    _source_id: UUID | None
    _logged: bool

    def __init__(self, roots: Sequence[str] = (), source_id: UUID | None = None) -> None:
        if not is_exactly(roots, list, tuple):
            raise InvalidValue("local roots must be a list or a tuple")
        if len(roots) > MAX_LOCAL_ROOTS:
            raise InvalidValue("too many local roots")
        if not all(local_roots_policy.canonical(root) for root in roots):
            raise InvalidValue("a local root is not a canonical absolute path")
        if source_id is not None and type(source_id) is not UUID:
            raise InvalidValue("source id must be a UUID")
        object.__setattr__(self, "_roots", tuple(roots))
        object.__setattr__(self, "_source_id", source_id)
        object.__setattr__(self, "_logged", False)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("LocalRoots is read-only")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("LocalRoots is read-only")

    @property
    def source_id(self) -> UUID | None:
        return self._source_id

    def allows(self, path: object) -> bool:
        """True only if ``path`` is canonical and equals an allowed root or lies under one."""
        return local_roots_policy.allows(self._roots, path)

    def check(self, path: object) -> None:
        """Return if :meth:`allows` is true; raise :class:`LocalRootRefused` (fixed text)."""
        if self.allows(path):
            return
        if not self._logged:
            object.__setattr__(self, "_logged", True)
            shown = None if self._source_id is None else str(self._source_id)
            logger.warning("local root refused", extra={"fields": {"source_id": shown}})
        raise LocalRootRefused()

    def __reduce__(self) -> tuple[object, ...]:
        # A copy or a pickle is built again through ``__init__``, so its roots are checked again.
        return (type(self), (self._roots, self._source_id))

    def __repr__(self) -> str:
        return f"<LocalRoots {len(self._roots)} roots>"

    def __str__(self) -> str:
        return self.__repr__()


def no_local_roots(source_id: UUID | None = None) -> LocalRoots:
    """The view that allows nothing (``Source``'s default, and an unset ``BRAIN_LOCAL_ROOTS``)."""
    return LocalRoots((), source_id)


def allowed_local_roots(roots: Sequence[str], source_id: UUID | None = None) -> LocalRoots:
    """The constructor helper (core and ``brain.testing`` only; not re-exported to connectors):
    the view of ``roots``, each canonical, at most :data:`MAX_LOCAL_ROOTS`."""
    return LocalRoots(roots, source_id)


def for_source(view: LocalRoots, source_id: UUID) -> LocalRoots:
    """``view`` for ``source_id``: itself if it was built for that source, a copy of its roots if
    it was built for none (``Source`` binds an unbound view this way)."""
    if view.source_id == source_id:
        return view
    return LocalRoots(view._roots, source_id)
