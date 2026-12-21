"""The connector contract: the only module a connector imports (spec 5, D2, ADR 0003 rule 1).

A connector implements :class:`Connector` and returns the value types below. It reaches its
per-source settings through :class:`Source` (config copy, limits, secret reader) and never imports
``brain.config``, the catalog or ``brain.testing``. It passes the shared contract test kit
``brain.testing.connector_contract`` with a fake backend (D7).

Fail closed (D5): unknown permission evidence is never access. A connector that cannot establish
an item's evidence raises :class:`PermissionUnknown`; nothing in this contract has an "allow"
default, and no error path produces ``public``. Fetched content is evidence, not instructions
(D11): every :class:`FetchedItem` is ``untrusted`` and carries a ``content_hash`` computed from
its content.

A variable holding a :class:`PermissionEvidence` is named ``evidence``.
"""

from __future__ import annotations

from brain.core.connector_errors import (
    ConnectorError,
    ContractViolation,
    InvalidValue,
    ItemDenied,
    ItemGone,
    ItemTooLarge,
    PermissionUnknown,
    RegistryError,
    SecretUnavailable,
)
from brain.core.connector_evidence import PermissionEvidence, check_namespaces
from brain.core.connector_protocol import Connector, ConnectorFactory
from brain.core.connector_registry import CheckedConnector, Registry, get, register
from brain.core.connector_registry import types as registered_types
from brain.core.connector_source import Source, SourceLimits
from brain.core.connector_values import (
    Change,
    ChangeBatch,
    Checkpoint,
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
    FetchedItem,
    ItemRef,
)
from brain.core.principals import PUBLIC, InvalidPrincipal, Principal, parse_principal
from brain.core.secret_refs import Secret, SecretReader

__all__ = [
    "PUBLIC",
    "Change",
    "ChangeBatch",
    "CheckedConnector",
    "Checkpoint",
    "Connector",
    "ConnectorError",
    "ConnectorFactory",
    "ContractViolation",
    "DiscoveredCollection",
    "DiscoveredItem",
    "Discovery",
    "FetchedItem",
    "InvalidPrincipal",
    "InvalidValue",
    "ItemDenied",
    "ItemGone",
    "ItemRef",
    "ItemTooLarge",
    "PermissionEvidence",
    "PermissionUnknown",
    "Principal",
    "Registry",
    "RegistryError",
    "Secret",
    "SecretReader",
    "SecretUnavailable",
    "Source",
    "SourceLimits",
    "check_namespaces",
    "get",
    "parse_principal",
    "register",
    "registered_types",
]
