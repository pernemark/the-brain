"""The permission evidence read of one repository (``docs/work/M05-3.md`` decision 9).

:func:`read_repository` is the one function that gathers a repository's evidence from GitHub, with
the record it is made from; :func:`repository_permissions` gives the evidence alone. M05-13 adds the
optional ``presence`` step (3) and M05-18 the optional ``listed`` step (4); neither reads REST. The
order is fixed:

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
   (``inventory.check_organisation``) and then ``GET /orgs/{login}/teams`` as the team tree; when a
   repository team with read has a team below it, that tree and then the repository's teams once
   more (``docs/work/M05-24.md`` decision 7);
6. every ``Listing`` goes to M05-1's :func:`repository_evidence` exactly as the client returned it.

Gone, denied and ``ApiError`` after the record, a scope mismatch and a ``NotModified`` are
:class:`PermissionUnknown` (fixed text, raised outside the ``except`` block). Operational errors
propagate unchanged. No conditional request is sent: a 304 can never renew evidence, and each call
reads everything again with a new ``read_at``.

:func:`shared_permissions` is the evidence of a file, commit or tree item: that of the pair which
``kept_evidence`` keeps for the repository, else of a new read (``docs/work/M05-22.md`` decisions 4
to 6). With a kept pair a file still has its own presence check, on the kept record, and no request
is made. That check says nothing about the repository, so its failure leaves the pair.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from brain.connectors.github import repository_policy as repos
from brain.connectors.github import unknown_policy as fail
from brain.connectors.github.evidence_policy import Again, repository_evidence
from brain.connectors.github.inventory import RestApi, check_organisation
from brain.connectors.github.kept_evidence import KeptEvidence, Observed
from brain.connectors.github.presence_reads import Presence, check_presence
from brain.connectors.github.principal_ids_policy import valid_id
from brain.connectors.github.records_policy import Listing, TeamTree
from brain.connectors.github.rest_errors import ApiError
from brain.connectors.github.rest_values import ApiObject
from brain.connectors.github.sync_config_policy import Organisation, SyncSettings
from brain.connectors.github.sync_errors import ScopeMismatch
from brain.connectors.github.team_tree_policy import inherits
from brain.core.connector_api import ItemDenied, ItemGone, ItemRef, PermissionEvidence, Source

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
) -> tuple[Listing, Listing, TeamTree | None, Again | None]:
    collaborators = await client.get_listing(
        ("repositories", repository_id, "collaborators"), AFFILIATION_ALL
    )
    teams = await client.get_listing(("repositories", repository_id, "teams"))
    tree: TeamTree | None = None
    again: Again | None = None
    entries = teams.entries
    if (type(entries) is tuple or type(entries) is list) and len(entries) > 0:
        await check_organisation(client, organisation)
        path = ("orgs", organisation.login, "teams")
        tree = TeamTree(organisation.id, await client.get_listing(path))
        if inherits(teams, tree, organisation.id):
            second = TeamTree(organisation.id, await client.get_listing(path))
            again = Again(
                second, await client.get_listing(("repositories", repository_id, "teams"))
            )
    return collaborators, teams, tree, again


async def read_repository(
    client: RestApi,
    settings: SyncSettings,
    repository_id: int,
    *,
    now: Callable[[], datetime],
    presence: Presence | None = None,
    listed: ItemRef | None = None,
) -> Observed:
    """The record and the evidence of ``repository_id`` as read now (module docstring)."""
    read_at = now()
    if not valid_id(repository_id):
        raise fail.unknown(fail.ID)
    record = await _record(client, repository_id)
    organisation = _owner(record, repository_id, settings)
    collaborators: Listing | None = None
    teams: Listing | None = None
    tree: TeamTree | None = None
    again: Again | None = None
    assert type(record) is dict  # for the type checker: _owner refused anything else
    if presence is not None:
        await check_presence(presence, record, settings.web_origin)
    if listed is not None and not repos.states_access(listed.source_revision, record):
        raise fail.unknown(fail.CHANGED)
    if record.get("private") is True and record.get("disabled") is False:
        unreadable = False
        try:
            collaborators, teams, tree, again = await _listings(client, repository_id, organisation)
        except (ItemGone, ItemDenied, ApiError, ScopeMismatch):
            unreadable = True
        if unreadable:
            raise fail.unknown(fail.UNREADABLE)
    evidence = repository_evidence(
        host=settings.host,
        anonymous_public=settings.anonymous_public,
        repository_id=repository_id,
        repository=record,
        collaborators=collaborators,
        teams=teams,
        team_tree=tree,
        read_at=read_at,
        again=again,
    )
    return Observed(record, evidence)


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
    found = await read_repository(
        client, settings, repository_id, now=now, presence=presence, listed=listed
    )
    return found.evidence


async def shared_permissions(
    kept: KeptEvidence,
    source: Source,
    client: RestApi,
    settings: SyncSettings,
    repository_id: int,
    *,
    now: Callable[[], datetime],
    presence: Presence | None = None,
) -> PermissionEvidence:
    """The evidence of an item of ``repository_id``, kept or read now (module docstring)."""
    found = kept.get(source, repository_id)
    if found is None:
        found = await kept.read(
            source,
            repository_id,
            lambda: read_repository(client, settings, repository_id, now=now, presence=presence),
        )
    elif presence is not None:
        await check_presence(presence, found.record, settings.web_origin)
    return found.evidence
