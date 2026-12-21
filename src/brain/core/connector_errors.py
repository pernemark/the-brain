"""Errors of the connector contract (re-exported by ``brain.core.connector_api``).

Every message is fixed text: none carries a principal, a secret, content or a source value.
A connector that wraps a library error raises one of these ``from None``.
"""

from __future__ import annotations


class InvalidValue(ValueError):
    """A value type of the contract was built with an invalid field (a connector bug)."""


class ConnectorError(Exception):
    """The connector could not complete the call. The engine records a failure; nothing is
    granted, stored as current or deleted because of it."""


class ItemDenied(ConnectorError):
    """The platform's own credential may not read the item at the source."""


class ItemGone(ConnectorError):
    """The item does not exist at the source (deleted, or never existed)."""


class PermissionUnknown(ConnectorError):
    """The connector cannot establish the item's permission evidence. Unknown evidence is never
    access (spec D5): there is no fallback, default or ``public`` in its place."""


class SecretUnavailable(ConnectorError):
    """A secret reference is missing, not a valid secret name, unreadable or empty."""


class ContractViolation(ConnectorError):
    """A connector returned something the contract forbids (a principal outside its namespaces,
    another item's ref). The result is discarded; nothing from it is used."""


class ItemTooLarge(ContractViolation):
    """The item's content is larger than the source's ``max_item_bytes``. The engine records the
    item ``skipped`` (reason ``max_item_bytes``) by its type, never by reading the message.

    A connector may raise it from ``fetch`` before reading the whole content (from a size the
    source reports); the core raises its own, with fixed text, in either case. From any other
    method it is a plain :class:`ContractViolation` with fixed text.
    """


class RegistryError(Exception):
    """A connector type could not be registered or looked up."""
