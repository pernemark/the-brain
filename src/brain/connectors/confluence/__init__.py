"""Confluence Data Center connector: permission mapping (M06-1), client and sync (M06-2).

The mapping turns what the Data Center REST API reports (space view grants, the site-wide anonymous
setting, view restrictions of an item and its ancestors, user states, group memberships) into
``PermissionEvidence`` with ``confluence:`` principals; it is pure. The REST client, the connector
class and its cheap factory (``connector.factory``) are M06-2; the registration is M06-3. Only
``connector`` and ``client`` log, and only they and the read modules do I/O, through
``source.fetcher``.
"""

from __future__ import annotations

from brain.connectors.confluence.access_model import (
    NO_RESTRICTION,
    AccessInput,
    Grants,
    Membership,
    Node,
    NoRestriction,
    SiteAnonymous,
    Space,
    UserGrant,
    UserState,
)
from brain.connectors.confluence.access_policy import REASONS, AccessResult, map_access
from brain.connectors.confluence.instance import instance_key
from brain.connectors.confluence.principal_policy import (
    NAMESPACE,
    fold_group_name,
    group_principal,
    user_principal,
)
from brain.connectors.confluence.restriction_policy import parse_restrictions, with_user_states

CONNECTOR_TYPE = "confluence"

__all__ = [
    "CONNECTOR_TYPE",
    "NAMESPACE",
    "NO_RESTRICTION",
    "REASONS",
    "AccessInput",
    "AccessResult",
    "Grants",
    "Membership",
    "NoRestriction",
    "Node",
    "SiteAnonymous",
    "Space",
    "UserGrant",
    "UserState",
    "fold_group_name",
    "group_principal",
    "instance_key",
    "map_access",
    "parse_restrictions",
    "user_principal",
    "with_user_states",
]
