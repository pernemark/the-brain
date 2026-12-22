"""``Source``: the per-source settings a connector receives on every call (spec 5).

Connectors import only ``brain.core.connector_api`` (ADR 0003 rule 1), never ``brain.config`` or
the catalog, so everything a connector needs about its source travels here: the source id, the
connector type, a read-only deep copy of ``config``, the platform limits, and a
:class:`~brain.core.secret_refs.SecretReader` scoped to the names under this source's ``*_ref``
keys, the :class:`~brain.core.fetch_client.Fetcher` the core built for this source (the only
way a connector reaches the network; by default ``no_network()``, which reaches nothing), and the
source's :class:`~brain.core.git_mirror.MirrorStore` (by default the unavailable store), and the
read-only view of what the catalog knows of this source
(:class:`~brain.core.connector_known.KnownItems`, by default the unavailable view), and the
operator's local roots (:class:`~brain.core.local_roots.LocalRoots`, by default none: every local
path is refused). The fetcher, store and view must have been built for this source's id (the local
roots for it or for none), and the store must pin through this source's fetcher.
``repr`` and ``str`` show the id and type only; no config value or secret appears in them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any
from uuid import UUID

from brain.core.connector_errors import InvalidValue, SecretUnavailable
from brain.core.connector_fields import text
from brain.core.connector_known import KnownItems, no_known_items
from brain.core.exact_types import is_exactly
from brain.core.fetch_client import Fetcher, no_network
from brain.core.git_mirror import MirrorStore, no_mirrors
from brain.core.local_roots import LocalRoots, for_source, no_local_roots
from brain.core.secret_names_policy import is_secret_name
from brain.core.secret_refs import Secret, SecretReader

DEFAULT_MAX_ITEM_BYTES = 50 * 1024 * 1024
REF_SUFFIX = "_ref"


def frozen_copy(value: object) -> object:
    """A deep, read-only copy: mappings become ``MappingProxyType``, lists become tuples.

    Types are checked by identity (``is_exactly``), never with ``isinstance`` against an ABC or
    ``in``: a class whose metaclass answers those could pass as a mapping or as a ``str``.
    """
    if is_exactly(value, dict, MappingProxyType):
        assert isinstance(value, dict | MappingProxyType)  # for the type checker: exact already
        copied: dict[str, object] = {}
        for key, inner in value.items():
            if type(key) is not str:
                raise InvalidValue("config keys must be strings")
            copied[key] = frozen_copy(inner)
        return MappingProxyType(copied)
    if is_exactly(value, list, tuple):
        assert isinstance(value, list | tuple)  # for the type checker: exact already
        return tuple(frozen_copy(inner) for inner in value)
    if value is None or is_exactly(value, str, int, float, bool):
        return value
    raise InvalidValue("config holds a value that is not JSON")


def referenced_secrets(value: object) -> frozenset[str]:
    """The secret names under ``*_ref`` keys (lower-case suffix), at any depth of ``value``.

    Types are checked by identity (``is_exactly``), as in :func:`frozen_copy`, never with an ABC
    ``isinstance``: only a plain ``dict`` or ``MappingProxyType``, ``list`` or ``tuple`` is walked.
    """
    found: set[str] = set()
    if is_exactly(value, dict, MappingProxyType):
        assert isinstance(value, dict | MappingProxyType)  # for the type checker: exact already
        for key, inner in value.items():
            if type(key) is str and key.endswith(REF_SUFFIX) and is_secret_name(inner):
                found.add(inner)
            found |= referenced_secrets(inner)
    elif is_exactly(value, tuple, list):
        assert isinstance(value, tuple | list)  # for the type checker: exact already
        for inner in value:
            found |= referenced_secrets(inner)
    return frozenset(found)


@dataclass(frozen=True)
class SourceLimits:
    """Platform limits a connector must honour."""

    max_item_bytes: int = DEFAULT_MAX_ITEM_BYTES

    def __post_init__(self) -> None:
        if type(self.max_item_bytes) is not int or self.max_item_bytes < 1:
            raise InvalidValue("max_item_bytes must be a positive integer")


@dataclass(frozen=True, repr=False)
class Source:
    """One configured source instance, as a connector sees it."""

    id: UUID
    connector_type: str
    config: Mapping[str, Any]
    secrets: SecretReader = field(compare=False)
    limits: SourceLimits = field(default_factory=SourceLimits)
    fetcher: Fetcher = field(default_factory=no_network, compare=False)
    mirrors: MirrorStore = field(default_factory=no_mirrors, compare=False)
    known: KnownItems = field(default_factory=no_known_items, compare=False)
    local_roots: LocalRoots = field(default_factory=no_local_roots, compare=False)

    def __post_init__(self) -> None:
        if type(self.id) is not UUID:
            raise InvalidValue("source id must be a UUID")
        text(self.connector_type, "connector_type")
        if not is_exactly(self.config, dict, MappingProxyType):
            raise InvalidValue("config must be a mapping")
        if type(self.secrets) is not SecretReader:
            raise InvalidValue("secrets must be a SecretReader")
        if type(self.limits) is not SourceLimits:
            raise InvalidValue("limits must be SourceLimits")
        if type(self.fetcher) is not Fetcher:
            raise InvalidValue("fetcher must be the core's Fetcher")
        if self.fetcher.source_id not in (None, self.id):
            raise InvalidValue("the fetcher was built for another source")
        self._check_mirrors()
        self._check_known()
        self._check_local_roots()
        config = frozen_copy(self.config)
        object.__setattr__(self, "config", config)
        # The connector reaches only the secrets this source's own config names.
        object.__setattr__(self, "secrets", self.secrets.scoped(referenced_secrets(config)))

    def _check_mirrors(self) -> None:
        """``mirrors`` is exactly the core's store, for this source, pinning through this
        source's own fetcher; the unconfigured default becomes this source's unavailable store."""
        store = self.mirrors
        if type(store) is not MirrorStore:
            raise InvalidValue("mirrors must be the core's MirrorStore")
        if store.source_id is None and not store.available:
            object.__setattr__(self, "mirrors", no_mirrors(self.id))
        elif store.source_id != self.id:
            raise InvalidValue("the mirror store was built for another source")
        elif not store.uses_fetcher(self.fetcher):
            raise InvalidValue("the mirror store pins through another fetcher")

    def _check_known(self) -> None:
        """``known`` is exactly the core's view, for this source; the unconfigured default becomes
        this source's unavailable view."""
        view = self.known
        if type(view) is not KnownItems:
            raise InvalidValue("known must be the core's KnownItems")
        if view.source_id is None:
            object.__setattr__(self, "known", no_known_items(self.id))
        elif view.source_id != self.id:
            raise InvalidValue("the known items view was built for another source")

    def _check_local_roots(self) -> None:
        """``local_roots`` is exactly the core's view, for this source; a view built for no source
        (the default, which allows nothing, or the testing helper's) is bound to this one."""
        view = self.local_roots
        if type(view) is not LocalRoots:
            raise InvalidValue("local_roots must be the core's LocalRoots")
        if view.source_id is None:
            object.__setattr__(self, "local_roots", for_source(view, self.id))
        elif view.source_id != self.id:
            raise InvalidValue("the local roots were built for another source")

    def secret(self, key: str) -> Secret:
        """The secret named by the ``*_ref`` config key ``key`` (top level).

        The suffix is lower-case ``_ref`` exactly, as ``catalog.sources`` requires at write (a key
        such as ``Token_REF`` is refused there). Raises :class:`SecretUnavailable` (fixed text)
        when ``key`` does not end in ``_ref``, is not set, or names a secret that cannot be read.
        """
        if type(key) is not str or not key.endswith(REF_SUFFIX):
            raise SecretUnavailable("only a *_ref config key names a secret")
        name = self.config.get(key)
        if name is None:
            raise SecretUnavailable("the secret reference is not set")
        return self.secrets.read(name)

    def __repr__(self) -> str:
        return f"<Source {self.id} {self.connector_type}>"

    def __str__(self) -> str:
        return self.__repr__()
