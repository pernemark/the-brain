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

The connector (M05-3) is :class:`GitHubConnector` (``connector``): one item and one collection
``repo/<id>`` per repository of the configured organisations (``sync_config_policy``), read by
login after the organisation's numeric id is checked (``inventory``); ids, paths, links, revisions
and the repository view are ``repository_policy``. :func:`repository_permissions`
(``evidence_reads``) reads one repository's evidence by numeric id, without a conditional request
and with ``read_at`` taken first, and hands every listing unchanged to :func:`repository_evidence`.
An incomplete or unreadable inventory raises (``sync_errors``), so reconcile deletes nothing.

GitHub App authentication (M05-5): a source configures ``token_ref`` or ``app_id``,
``installation_id`` and ``private_key_ref`` (``app_config_policy``). In App mode
:class:`AppCredentials` (``app_credentials``) mints an installation token with
``POST /app/installations/{installation_id}/access_tokens`` (``app_tokens``, the second module that
calls ``source.fetcher``), authenticated by an RS256 App JWT (``jwt_policy``; key loading and the
signature in ``app_jwt``, the only module that reveals a secret or imports ``cryptography``). The
answer is checked by ``token_policy``; the token is cached in the connector instance's
:class:`InstallationTokens` and refreshed before it expires. :func:`default_client_factory`
(``client_factory``) builds each client with the provider :func:`credentials_for` chooses.

Files and commits (M05-4): the default branch of every usable repository is mirrored with
``source.mirrors`` under ``r<repository id>`` (``mirror_sync``, with a post-sync check of the
repository by id), with the Git credential of the source's mode (:class:`GitCredentials`,
``git_auth``; in App mode from the same token cache). Files (``repo/<id>/file/<E(path)>``) and
the most recent :data:`COMMIT_WINDOW` commits (``repo/<id>/commit/<sha>``) are listed from the
checked heads (``tree_listing``, ``git_items``), with ``git:<object id>`` revisions
(``git_path_policy``); ``changes`` is one ``v3`` pass (``changes_pass``, ``pass_policy``) of at
most :data:`CHANGES_PER_BATCH` changes and :data:`SYNCS_PER_BATCH` syncs; ``fetch`` serves a file
only at the revision it was given (``item_fetch``); ``permissions`` gives every known id form its
own repository's evidence (``item_ids_policy``). A repository item is served, and its evidence
known, only while the record read has the access facts its revision states (M05-18).

Issues and pull requests (M05-8): ``repo/<id>/issue/<n>`` and ``repo/<id>/pull/<n>``
(``thread_policy``), listed from every page of the repository's issues and pulls listings, at most
:data:`MAX_THREADS` (``thread_listings``), and reported in each repository's thread part of the
``v3`` pass. ``fetch`` and ``permissions`` first bind the thread record to its repository by
number, kind, ``base.repo.id`` or the exact ``repository_url`` (``thread_reads``), so a transferred
issue never gets its old repository's content or evidence; the view is ``thread_view_policy``.
A bound thread's evidence is its repository's, made from the record it was bound with. The items of
a repository, other than the repository item itself, share one read of both for at most a minute
(``kept_evidence``).
"""

from __future__ import annotations

from brain.connectors.github.app_credentials import (
    MAX_CACHED_TOKENS,
    AppCredentials,
    InstallationTokens,
)
from brain.connectors.github.changes_pass import CHANGES_PER_BATCH, SYNCS_PER_BATCH
from brain.connectors.github.client_factory import default_client_factory
from brain.connectors.github.connector import GitHubConnector
from brain.connectors.github.evidence_policy import MAX_PRINCIPALS, repository_evidence
from brain.connectors.github.evidence_reads import repository_permissions
from brain.connectors.github.git_auth import (
    AppGitCredentials,
    GitCredentials,
    TokenGitCredentials,
)
from brain.connectors.github.inventory import MAX_REPOSITORIES
from brain.connectors.github.principal_ids_policy import (
    CONNECTOR_TYPE,
    NAMESPACE,
    instance_users_principal,
    org_members_principal,
    team_principal,
    user_principal,
)
from brain.connectors.github.records_policy import MAX_ENTRIES, Listing, TeamTree
from brain.connectors.github.rest_auth import (
    CredentialProvider,
    TokenCredentials,
    credentials_for,
)
from brain.connectors.github.rest_client import MAX_PAGE_BYTES, MAX_PAGES, GitHubClient
from brain.connectors.github.rest_errors import (
    ApiError,
    ApiUnavailable,
    AppAuthFailed,
    AuthFailed,
    CallInvalid,
    ConfigInvalid,
)
from brain.connectors.github.rest_values import ApiObject, NotModified
from brain.connectors.github.sync_errors import (
    ListingIncomplete,
    ListingInvalid,
    ListingUnavailable,
    MirrorMoved,
    MirrorNotReady,
    RevisionMismatch,
    ScopeMismatch,
)
from brain.connectors.github.thread_listings import MAX_THREADS
from brain.connectors.github.token_policy import MAX_TOKEN_LIFETIME, REFRESH_MARGIN
from brain.connectors.github.tree_listing import COMMIT_WINDOW
from brain.connectors.github.unknown_policy import MESSAGES
from brain.core.connector_api import RateLimited

__all__ = [
    "CHANGES_PER_BATCH",
    "COMMIT_WINDOW",
    "CONNECTOR_TYPE",
    "MAX_CACHED_TOKENS",
    "MAX_ENTRIES",
    "MAX_PAGES",
    "MAX_PAGE_BYTES",
    "MAX_PRINCIPALS",
    "MAX_REPOSITORIES",
    "MAX_THREADS",
    "MAX_TOKEN_LIFETIME",
    "MESSAGES",
    "NAMESPACE",
    "REFRESH_MARGIN",
    "SYNCS_PER_BATCH",
    "ApiError",
    "ApiObject",
    "ApiUnavailable",
    "AppAuthFailed",
    "AppCredentials",
    "AppGitCredentials",
    "AuthFailed",
    "CallInvalid",
    "ConfigInvalid",
    "CredentialProvider",
    "GitCredentials",
    "GitHubClient",
    "GitHubConnector",
    "InstallationTokens",
    "Listing",
    "ListingIncomplete",
    "ListingInvalid",
    "ListingUnavailable",
    "MirrorMoved",
    "MirrorNotReady",
    "NotModified",
    "RateLimited",
    "RevisionMismatch",
    "ScopeMismatch",
    "TeamTree",
    "TokenCredentials",
    "TokenGitCredentials",
    "credentials_for",
    "default_client_factory",
    "instance_users_principal",
    "org_members_principal",
    "repository_evidence",
    "repository_permissions",
    "team_principal",
    "user_principal",
]
