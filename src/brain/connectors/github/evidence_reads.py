"""The permission evidence read of one repository (``docs/work/M05-3.md`` decision 9).

:func:`repository_permissions` is the one function that gathers a repository's evidence from
GitHub; M05-4 and M05-8 reuse it unchanged. M05-13 adds the optional ``presence`` step (3) and
M05-18 the optional ``listed`` step (4); neither reads REST. The order is fixed:

1. ``read_at = now()``, before the first request;
2. ``GET /repositories/{id}`` without an ETag: gone and denied propagate (both hide the item); an
   unreadable answer, a record of another id, or an owner that is not a configured
   organisation, is unknown (before any listing is read);
3. for a ``file`` or ``file-sha256`` id only (``presence`` given), the read-only mirror check of
   ``presence_reads`` on this same record: absent is ``ItemGone``, cannot tell is unknown, both
   before any listing is read (``docs/work/M05-13.md`` decision 2);
4. for a ``repo`` id only (``listed`` given), the ref's revision must state the access facts of
   this same record (``repository_policy.states_access``): other facts, or no revision, is unknown
   before any listing is read, and nothing is read again (``docs/work/M05-18.md`` decision 2);
5. only when ``private`` is exactly ``True`` and ``disabled`` exactly ``False``:
   ``GET /repositories/{id}/collaborators?affiliation=all`` and ``GET /repositories/{id}/teams``,
   every page; when the teams listing has an entry, the organisation check by id
   (``inventory.check_organisation``) and then ``GET /orgs/{login}/teams`` as the team tree;
6. every ``Listing`` goes to M05-1's :func:`repository_evidence` exactly as the client returned it.

Gone, denied and ``ApiError`` after the record, a scope mismatch and a ``NotModified`` are
:class:`PermissionUnknown` (fixed text, raised outside the ``except`` block). Operational errors
propagate unchanged. No conditional request is sent and nothing is kept between calls: a 304 can
never renew evidence, and each call reads everything again with a new ``read_at``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from brain.connectors.github import repository_policy as repos
from brain.connectors.github import unknown_policy as fail
from brain.connectors.github.evidence_policy import repository_evidence
from brain.connectors.github.inventory import RestApi, check_organisation
from brain.connectors.github.presence_reads import Presence, check_presence
from brain.connectors.github.principal_ids_policy import valid_id
from brain.connectors.github.records_policy import Listing, TeamTree
from brain.connectors.github.rest_errors import ApiError
from brain.connectors.github.rest_values import ApiObject
from brain.connectors.github.sync_config_policy import Organisation, SyncSettings
from brain.connectors.github.sync_errors import ScopeMismatch
from brain.core.connector_api import ItemDenied, ItemGone, ItemRef, PermissionEvidence

AFFILIATION_ALL = (("affiliation", "all"),)


async def _record(client: RestApi, repository_id: int) -> object:
    """The decoded repository record; gone and denied propagate, anything unreadable is None."""
    unreadable = False
    answer: object = None
    try:
        answer = await client.get_object(("repositories", repository_id))
    except ApiError:
        unreadable = True
    if unreadable or type(answer) is not ApiObject:
        raise fail.unknown(fail.UNREADABLE)
    return answer.data


def _owner(record: object, repository_id: int, settings: SyncSettings) -> Organisation:
    """The configured organisation owning ``record``, a record of ``repository_id``."""
    if type(record) is dict:
        record_id = record.get("id")
        if type(record_id) is not int or record_id != repository_id:
            raise fail.unknown(fail.OTHER_REPOSITORY)
    owner = record.get("owner") if type(record) is dict else None
    organisation = settings.organisation(owner.get("id")) if type(owner) is dict else None
    if organisation is None:
        raise fail.unknown(fail.OUT_OF_SCOPE)
    return organisation


async def _listings(
    client: RestApi, repository_id: int, organisation: Organisation
) -> tuple[Listing, Listing, TeamTree | None]:
    collaborators = await client.get_listing(
        ("repositories", repository_id, "collaborators"), AFFILIATION_ALL
    )
    teams = await client.get_listing(("repositories", repository_id, "teams"))
    tree: TeamTree | None = None
    entries = teams.entries
    if (type(entries) is tuple or type(entries) is list) and len(entries) > 0:
        await check_organisation(client, organisation)
        tree = TeamTree(
            organisation.id, await client.get_listing(("orgs", organisation.login, "teams"))
        )
    return collaborators, teams, tree


async def repository_permissions(
    client: RestApi,
    settings: SyncSettings,
    repository_id: int,
    *,
    now: Callable[[], datetime],
    presence: Presence | None = None,
    listed: ItemRef | None = None,
) -> PermissionEvidence:
    """The evidence of repository ``repository_id`` as read now (module docstring)."""
    read_at = now()
    if not valid_id(repository_id):
        raise fail.unknown(fail.ID)
    record = await _record(client, repository_id)
    organisation = _owner(record, repository_id, settings)
    collaborators: Listing | None = None
    teams: Listing | None = None
    tree: TeamTree | None = None
    assert type(record) is dict  # for the type checker: _owner refused anything else
    if presence is not None:
        await check_presence(presence, record, settings.web_origin)
    if listed is not None and not repos.states_access(listed.source_revision, record):
        raise fail.unknown(fail.CHANGED)
    if record.get("private") is True and record.get("disabled") is False:
        unreadable = False
        try:
            collaborators, teams, tree = await _listings(client, repository_id, organisation)
        except (ItemGone, ItemDenied, ApiError, ScopeMismatch):
            unreadable = True
        if unreadable:
            raise fail.unknown(fail.UNREADABLE)
    return repository_evidence(
        host=settings.host,
        anonymous_public=settings.anonymous_public,
        repository_id=repository_id,
        repository=record,
        collaborators=collaborators,
        teams=teams,
        team_tree=tree,
        read_at=read_at,
    )
