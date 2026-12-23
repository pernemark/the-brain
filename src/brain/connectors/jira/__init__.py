"""Jira Data Center connector: permission mapping (M06-5), client and sync (M06-6).

The mapping maps what the Data Center REST API reports for a project, an issue or a comment
(``BROWSE_PROJECTS`` grants, project role actors, the issue security level, comment visibility,
group memberships, user states, the site anonymous setting) to ``PermissionEvidence`` with
``jira:`` principals and ``public``. The connector class and its factory ``factory`` are in
:mod:`brain.connectors.jira.connector`; the worker registers it in
``brain.worker.connectors``, and nothing here registers.
"""

from __future__ import annotations

from brain.connectors.jira.access_model import (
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
    Site,
    UserLookup,
    UserRef,
    UserState,
)
from brain.connectors.jira.access_policy import MAX_PRINCIPALS, AccessResult, map_access
from brain.connectors.jira.holder_policy import REASONS
from brain.connectors.jira.instance import instance_key
from brain.connectors.jira.payload_policy import (
    parse_browse_grants,
    parse_comment_visibility,
    parse_role_actors,
    with_users,
)
from brain.connectors.jira.principal_policy import (
    NAMESPACE,
    app_principal,
    authenticated_principal,
    fold_group_name,
    group_principal,
    user_principal,
)
from brain.connectors.jira.value_check import MAX_LISTING

CONNECTOR_TYPE = "jira"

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
    "NoSecurity",
    "NoVisibility",
    "Nobody",
    "Project",
    "RoleActors",
    "RoleRef",
    "RoleVisibility",
    "SecurityLevel",
    "Site",
    "UserLookup",
    "UserRef",
    "UserState",
    "app_principal",
    "authenticated_principal",
    "fold_group_name",
    "group_principal",
    "instance_key",
    "map_access",
    "parse_browse_grants",
    "parse_comment_visibility",
    "parse_role_actors",
    "user_principal",
    "with_users",
]
