"""GitHub permission mapping: repository and team access to ``github:`` principals (M05-1).

Pure rule modules only (no I/O, no network, no logging, no state, no connector class and no
registration). :func:`repository_evidence` turns the decoded bodies of these REST resources, all
fetched by numeric id, into the ``PermissionEvidence`` of one repository:

- ``repository``: ``GET /repositories/{repository_id}``;
- ``collaborators``: ``GET /repositories/{repository_id}/collaborators?affiliation=all``, every
  page, as a :class:`Listing`;
- ``teams``: ``GET /repositories/{repository_id}/teams``, every page, as a :class:`Listing`;
- ``team_tree``: the owning organisation's complete team listing (``GET /orgs/{org}/teams``),
  every page, as a :class:`TeamTree` with the organisation's numeric id.

The principal shapes (the contract for the deployment's mapping provider) are in
``principal_ids_policy``: ``github:user/<host>/<user_id>``, ``github:team/<host>/<team_id>``,
``github:org-members/<host>/<org_id>`` and ``github:instance-users/<host>``.
"""

from __future__ import annotations

from brain.connectors.github.evidence_policy import MAX_PRINCIPALS, repository_evidence
from brain.connectors.github.principal_ids_policy import (
    CONNECTOR_TYPE,
    NAMESPACE,
    instance_users_principal,
    org_members_principal,
    team_principal,
    user_principal,
)
from brain.connectors.github.records_policy import MAX_ENTRIES, Listing, TeamTree
from brain.connectors.github.unknown_policy import MESSAGES

__all__ = [
    "CONNECTOR_TYPE",
    "MAX_ENTRIES",
    "MAX_PRINCIPALS",
    "MESSAGES",
    "NAMESPACE",
    "Listing",
    "TeamTree",
    "instance_users_principal",
    "org_members_principal",
    "repository_evidence",
    "team_principal",
    "user_principal",
]
