"""Confluence Cloud connector: the permission mapping (M06-14) and the sync (M06-15).

:mod:`~brain.connectors.confluencecloud.connector` reads the site; there is no factory and no
registration yet (M06-16). The mapping turns what the Confluence Cloud REST API reports of one item
(space permissions or role assignments, the restriction states and permissions of it and of
everything above it, group members, accounts) into ``PermissionEvidence`` with
``confluencecloud:`` principals. It is pure.
"""

from __future__ import annotations

from brain.connectors.confluencecloud.access_model import (
    AccessInput,
    Account,
    Holder,
    Listing,
    Membership,
    Node,
    Role,
    RoleAssignment,
    Space,
    SpaceEntry,
)
from brain.connectors.confluencecloud.access_policy import REASONS, AccessResult, map_access
from brain.connectors.confluencecloud.chain_policy import (
    Above,
    Chain,
    join_ancestors,
    parse_ancestors,
)
from brain.connectors.confluencecloud.instance import instance_key
from brain.connectors.confluencecloud.member_policy import parse_group_members, parse_users
from brain.connectors.confluencecloud.principal_policy import (
    NAMESPACE,
    group_principal,
    licensed_principal,
    user_principal,
)
from brain.connectors.confluencecloud.restriction_policy import (
    parse_content_permissions,
    parse_restriction_state,
)
from brain.connectors.confluencecloud.shape_policy import Page
from brain.connectors.confluencecloud.space_policy import (
    parse_role_assignments,
    parse_role_mode,
    parse_roles,
    parse_space_permissions,
)

CONNECTOR_TYPE = "confluencecloud"

__all__ = [
    "CONNECTOR_TYPE",
    "NAMESPACE",
    "REASONS",
    "Above",
    "AccessInput",
    "AccessResult",
    "Account",
    "Chain",
    "Holder",
    "Listing",
    "Membership",
    "Node",
    "Page",
    "Role",
    "RoleAssignment",
    "Space",
    "SpaceEntry",
    "group_principal",
    "instance_key",
    "join_ancestors",
    "licensed_principal",
    "map_access",
    "parse_ancestors",
    "parse_content_permissions",
    "parse_group_members",
    "parse_restriction_state",
    "parse_role_assignments",
    "parse_role_mode",
    "parse_roles",
    "parse_space_permissions",
    "parse_users",
    "user_principal",
]
