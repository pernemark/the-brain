"""Pure rules of source onboarding (``docs/work/M12-8.md`` decisions 4, 5, 7 and 8). No I/O.

- **References.** :func:`key_paths` walks a configuration as ``connector_source.referenced_secrets``
  does and says where each name stands (``config.auth.credential_ref``, ``config.sites[0].a_ref``).
- **Names a source never gets.** A platform secret, and a name that starts with ``ui.`` and is not
  this source's own (``docs/work/M13-2.md``). :func:`platform_refusal` and
  :func:`reserved_refusal` give the fixed text; the settings-named embeddings credential is asked
  first, so a deployment whose setting names ``database_password`` gets the embeddings text.
- **An address with a credential in it.** :func:`credential_address` finds one; every operator
  would see it. A heuristic; a credential in the place of a name is for
  ``credential_name_policy``, and a pasted one under another key is not found.
- **The state of a binding.** :func:`plan` computes it with the same two functions as the engine
  (``effective_names``, ``binding_state``), so ``show`` and the enable gate cannot disagree with
  what a job would read.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Final
from uuid import UUID

from brain.core.connector_source import REF_SUFFIX
from brain.core.exact_types import is_exactly
from brain.core.secret_binding_policy import (
    Binding,
    binding_state,
    config_digest,
    effective_names,
    platform_secret_names,
)
from brain.core.secret_names_policy import is_secret_name
from brain.core.source_secret_names_policy import is_foreign

ROOT: Final = "config"
CURRENT: Final = "current"
BINDABLE: Final = "bindable"
PLATFORM: Final = "platform"
RESERVED: Final = "reserved"

EMBEDDINGS_TEXT: Final = (
    "`{where}` names the embeddings credential (the secret named by "
    "`BRAIN_EMBEDDINGS_CREDENTIAL_REF`); it is a platform secret and is never bound to a source"
)
DATABASE_TEXT: Final = (
    "`{where}` names the database password, a platform secret; it is never bound to a source"
)
CONTENT_STORE_TEXT: Final = (
    "`{where}` names a content store key, a platform secret; it is never bound to a source"
)
PLATFORM_TEXT: Final = "`{where}` names a platform secret; it is never bound to a source"
RESERVED_TEXT: Final = (
    "`{where}` holds a name that starts with `ui.`: such a name is a credential entered for one "
    "source, and not for this one"
)
ADDRESS_TEXT: Final = (
    "`{where}` is an address that holds a user name or a password (`@` before the path): enter the "
    "credential on its own and reference it"
)
_CREDENTIAL_ADDRESS: Final = re.compile(r"\s*[A-Za-z][A-Za-z0-9+.-]*://[^/?#]*@")
_FIXED_TEXTS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "database_password": DATABASE_TEXT,
        "content_store_access_key": CONTENT_STORE_TEXT,
        "content_store_secret_key": CONTENT_STORE_TEXT,
    }
)
_LOCK_PREFIX: Final = b"brain.operations.onboard.add\x00"


@dataclass(frozen=True, repr=False)
class Reference:
    """One secret name a configuration references, every place that holds it, and its class."""

    name: str
    paths: tuple[str, ...]
    kind: str

    def __repr__(self) -> str:
        return f"<Reference {self.kind}>"


@dataclass(frozen=True, repr=False)
class Plan:
    """What the operator reviews: the digest a binding pins, the references and the binding."""

    digest: str
    references: tuple[Reference, ...]
    state: str  # none, outdated, partial or current
    bound: tuple[str, ...]

    def __repr__(self) -> str:
        return f"<Plan {self.state} {len(self.references)} references>"


def key_paths(config: object) -> dict[str, tuple[str, ...]]:
    """Every referenced secret name with the paths of the keys that hold it, in document order.
    The names are exactly those of ``referenced_secrets``."""
    found: dict[str, list[str]] = {}
    _walk(config, ROOT, found)
    return {name: tuple(paths) for name, paths in found.items()}


def _walk(value: object, where: str, found: dict[str, list[str]]) -> None:
    if is_exactly(value, dict, MappingProxyType):
        assert isinstance(value, dict | MappingProxyType)  # for the type checker: exact already
        for key, inner in value.items():
            path = f"{where}.{key}"
            if type(key) is str and key.endswith(REF_SUFFIX) and is_secret_name(inner):
                found.setdefault(inner, []).append(path)
            _walk(inner, path, found)
    elif is_exactly(value, list, tuple):
        assert isinstance(value, list | tuple)  # for the type checker: exact already
        for place, inner in enumerate(value):
            _walk(inner, f"{where}[{place}]", found)


def credential_address(value: object, where: str = ROOT) -> str | None:
    """The key path of the first text in ``value`` that is an address with user information, or
    None. The guarded fetcher refuses such an address too.

    One member at a time: a path is made only on the way into a container and for the text that is
    reported, so the memory grows with the depth and not with the number of members."""
    if isinstance(value, str):
        return where if _CREDENTIAL_ADDRESS.match(value) else None
    if isinstance(value, Mapping):
        for key, inner in value.items():
            if _may_hold_address(inner):
                found = credential_address(inner, f"{where}.{key}")
                if found is not None:
                    return found
    elif isinstance(value, list):
        for place, inner in enumerate(value):
            if _may_hold_address(inner):
                found = credential_address(inner, f"{where}[{place}]")
                if found is not None:
                    return found
    return None


def _may_hold_address(value: object) -> bool:
    """False for what cannot hold one, before its path is made."""
    if isinstance(value, str):
        return _CREDENTIAL_ADDRESS.match(value) is not None
    return isinstance(value, Mapping | list)


def platform_refusal(name: str, where: str, settings_named: str | None) -> str | None:
    """The fixed text for a platform secret's name at ``where``, or None for any other name."""
    if settings_named is not None and name == settings_named:
        return EMBEDDINGS_TEXT.format(where=where)
    if name not in platform_secret_names(settings_named):
        return None
    return _FIXED_TEXTS.get(name, PLATFORM_TEXT).format(where=where)


def reserved_refusal(name: str, where: str, source_id: UUID | None) -> str | None:
    """The fixed text for a reserved name that is not ``source_id``'s own, or None. A source that
    does not exist yet (None) has no name of its own."""
    return RESERVED_TEXT.format(where=where) if is_foreign(name, source_id) else None


def references(
    config: object, source_id: UUID | None, settings_named: str | None
) -> tuple[Reference, ...]:
    """The references of ``config``, by name."""

    def kind(name: str) -> str:
        if name in platform_secret_names(settings_named):
            return PLATFORM
        return RESERVED if is_foreign(name, source_id) else BINDABLE

    return tuple(
        Reference(name, paths, kind(name)) for name, paths in sorted(key_paths(config).items())
    )


def plan(
    source_id: UUID,
    connector_type: str,
    config: Mapping[str, Any],
    binding: Binding | None,
    settings_named: str | None,
) -> Plan:
    """The plan of one source row. ``state`` is ``current`` when every referenced name is
    effective (none referenced included): only then may the source be enabled."""
    found = references(config, source_id, settings_named)
    referenced = frozenset(each.name for each in found)
    digest = config_digest(connector_type, config)
    effective = effective_names(referenced, binding, digest, settings_named=settings_named)
    return Plan(
        digest,
        found,
        binding_state(referenced, binding, digest, effective) or CURRENT,
        () if binding is None else tuple(sorted(binding.names)),
    )


def add_lock_key(name: str) -> int:
    """The transaction advisory lock that serializes two ``add`` of one name: a signed 64-bit
    hash of a fixed prefix and the name."""
    digest = hashlib.sha256(_LOCK_PREFIX + name.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big", signed=True)
