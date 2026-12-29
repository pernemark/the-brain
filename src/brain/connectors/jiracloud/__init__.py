"""Jira Cloud connector: the permission mapping (M06-11).

It maps what the Jira Cloud REST API reports for a project, an issue or a comment
(``BROWSE_PROJECTS`` grants, project role actors, the members of the issue security level, comment
visibility, group memberships, accounts) to ``PermissionEvidence`` with ``jiracloud:`` principals,
never ``public``. The client and the sync are M06-12, the factory M06-13; nothing here registers.
"""

from __future__ import annotations

from brain.connectors.jiracloud.access_model import (
    NO_SECURITY,
    NO_VISIBILITY,
    NOBODY,
    AccessRequest,
    Actors,
    Comment,
    FieldValue,
    Grants,
    GroupVisibility,
    Holder,
    Issue,
    Membership,
    Nobody,
    NoSecurity,
    NoVisibility,
    Project,
    RoleActors,
    RoleRef,
    RoleVisibility,
    SecurityLevel,
    UserRef,
    UserState,
)
from brain.connectors.jiracloud.access_policy import (
    MAX_PRINCIPALS,
    AccessResult,
    Needed,
    map_access,
    needed,
)
from brain.connectors.jiracloud.holder_policy import REASONS
from brain.connectors.jiracloud.instance import instance_key
from brain.connectors.jiracloud.payload_policy import (
    parse_browse_grants,
    parse_comment_visibility,
    parse_group_members,
    parse_level_members,
    parse_role_actors,
    parse_user,
)
from brain.connectors.jiracloud.principal_policy import (
    NAMESPACE,
    app_principal,
    authenticated_principal,
    group_principal,
    user_principal,
)
from brain.connectors.jiracloud.value_check import MAX_LISTING

CONNECTOR_TYPE = "jiracloud"

__all__ = [
    "CONNECTOR_TYPE",
    "MAX_LISTING",
    "MAX_PRINCIPALS",
    "NAMESPACE",
    "NOBODY",
    "NO_SECURITY",
    "NO_VISIBILITY",
    "REASONS",
    "AccessRequest",
    "AccessResult",
    "Actors",
    "Comment",
    "FieldValue",
    "Grants",
    "GroupVisibility",
    "Holder",
    "Issue",
    "Membership",
    "Needed",
    "NoSecurity",
    "NoVisibility",
    "Nobody",
    "Project",
    "RoleActors",
    "RoleRef",
    "RoleVisibility",
    "SecurityLevel",
    "UserRef",
    "UserState",
    "app_principal",
    "authenticated_principal",
    "group_principal",
    "instance_key",
    "map_access",
    "needed",
    "parse_browse_grants",
    "parse_comment_visibility",
    "parse_group_members",
    "parse_level_members",
    "parse_role_actors",
    "parse_user",
    "user_principal",
]
