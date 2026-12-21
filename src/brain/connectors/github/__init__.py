"""GitHub permission mapping: repository and team access to ``github:`` principals (M05-1).

The permission mapping is pure rule modules (no I/O, no network, no logging, no state); the
package has no connector class and no registration. :func:`repository_evidence` turns the
decoded bodies of these REST resources, all fetched by numeric id, into the
``PermissionEvidence`` of one repository:

- ``repository``: ``GET /repositories/{repository_id}``;
- ``collaborators``: ``GET /repositories/{repository_id}/collaborators?affiliation=all``, every
  page, as a :class:`Listing`;
- ``teams``: ``GET /repositories/{repository_id}/teams``, every page, as a :class:`Listing`;
- ``team_tree``: the owning organisation's complete team listing (``GET /orgs/{org}/teams``),
  every page, as a :class:`TeamTree` with the organisation's numeric id.

The principal shapes (the contract for the deployment's mapping provider) are in
``principal_ids_policy``: ``github:user/<host>/<user_id>``, ``github:team/<host>/<team_id>``,
``github:org-members/<host>/<org_id>`` and ``github:instance-users/<host>``.

The REST client (M05-2) fetches those bodies: :class:`GitHubClient` (``rest_client``, the only
module that calls ``source.fetcher``) over the checked ``api_url`` (``api_config_policy``), with
the token as a ``Credential`` bound to the API origin (:class:`TokenCredentials`, ``rest_auth``),
strict bounded JSON (``json_policy``), status and rate-limit rules (``status_policy``,
``rate_policy``), all-or-nothing pagination (``paging_policy``) and fixed-text errors
(``rest_errors``). The ``*_policy`` modules stay pure; ``rest_client`` does the I/O through the
source's fetcher and logs one fixed record per failed call (no URL, body or secret).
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
from brain.connectors.github.rest_auth import CredentialProvider, TokenCredentials
from brain.connectors.github.rest_client import MAX_PAGE_BYTES, MAX_PAGES, GitHubClient
from brain.connectors.github.rest_errors import (
    ApiError,
    ApiUnavailable,
    AuthFailed,
    ConfigInvalid,
    RateLimited,
)
from brain.connectors.github.rest_values import ApiObject, NotModified
from brain.connectors.github.unknown_policy import MESSAGES

__all__ = [
    "CONNECTOR_TYPE",
    "MAX_ENTRIES",
    "MAX_PAGES",
    "MAX_PAGE_BYTES",
    "MAX_PRINCIPALS",
    "MESSAGES",
    "NAMESPACE",
    "ApiError",
    "ApiObject",
    "ApiUnavailable",
    "AuthFailed",
    "ConfigInvalid",
    "CredentialProvider",
    "GitHubClient",
    "Listing",
    "NotModified",
    "RateLimited",
    "TeamTree",
    "TokenCredentials",
    "instance_users_principal",
    "org_members_principal",
    "repository_evidence",
    "team_principal",
    "user_principal",
]
