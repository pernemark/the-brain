"""Helpers of the M05-3 connector tests: synthetic organisations, records, exchanges and rigs.

Synthetic data only: the hosts ``api.github.com`` (replayed, never reached) and
``ghes.example.test``; the logins ``synthetic-org``, ``synthetic-org-2`` and ``synthetic-user-N``;
made-up numeric ids and a made-up token. The fetch layer runs for real over the replay transport.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from brain.connectors.github import GitHubClient, GitHubConnector, Listing
from brain.connectors.github import repository_policy as repos
from brain.connectors.github.kept_evidence import EVIDENCE_MAX_AGE
from brain.connectors.github.rest_values import ApiObject, NotModified
from brain.core.connector_api import ItemRef, KnownItems, Source, SourceLimits
from brain.testing.connector_contract_known import KitView
from brain.testing.fake_connector import make_source
from brain.testing.fake_fetch import Exchange, ReplayTransport, load_exchanges, replay_fetcher
from tests.connectors.github.rest_support import SECRET_NAME, Clock, Reads, answer, ok

FIXTURES = Path(__file__).parent / "fixtures" / "sync"
API = "https://api.github.com"
GHES_API = "https://ghes.example.test/api/v3"
ORG = "synthetic-org"
ORG_ID = 500
ORG2 = "synthetic-org-2"
ORG2_ID = 600
ORGS: tuple[tuple[str, int], ...] = ((ORG, ORG_ID),)
TWO_ORGS: tuple[tuple[str, int], ...] = ((ORG, ORG_ID), (ORG2, ORG2_ID))
START = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
BAD = ("X-Synthetic", "dropped\x01value")  # fails the layer's header rules: dropped and counted
DENIED_NO_HEADERS = 403  # a 403 with no rate-limit headers: as if the layer dropped them
LISTED = "state:" + "0" * 64  # a revision, as a listing gives an item one (M05-23)
REPOS_QUERY = "type=all&sort=created&direction=asc&per_page=100"


def fixture(name: str) -> list[Exchange]:
    return load_exchanges(FIXTURES / name)


def without_git(exchanges: list[Exchange]) -> list[Exchange]:
    """``exchanges`` with every listed repository ``disabled``: no sync and an empty Git part
    (M05-4), for the tests of the repository items alone."""
    for exchange in exchanges:
        if "/repos?" in exchange.url and isinstance(exchange.body, bytes):
            listed = json.loads(exchange.body)
            for value in listed:
                value["disabled"] = True
            exchange.body = json.dumps(listed).encode("utf-8")
    return exchanges


def config(
    api_url: str = API,
    orgs: tuple[tuple[str, int], ...] = ORGS,
    anonymous_public: bool = True,
) -> dict[str, Any]:
    return {
        "api_url": api_url,
        "token_ref": SECRET_NAME,
        "anonymous_public": anonymous_public,
        "organisations": [{"login": login, "id": org_id} for login, org_id in orgs],
    }


def org_url(login: str = ORG, api: str = API) -> str:
    return f"{api}/orgs/{login}"


def repos_url(login: str = ORG, api: str = API, page: int = 1) -> str:
    url = f"{api}/orgs/{login}/repos?{REPOS_QUERY}"
    return url if page == 1 else f"{url}&page={page}"


def repo_url(repository_id: int, api: str = API) -> str:
    return f"{api}/repositories/{repository_id}"


def collaborators_url(repository_id: int, api: str = API, page: int = 1) -> str:
    url = f"{api}/repositories/{repository_id}/collaborators?affiliation=all&per_page=100"
    return url if page == 1 else f"{url}&page={page}"


def teams_url(repository_id: int, api: str = API, page: int = 1) -> str:
    url = f"{api}/repositories/{repository_id}/teams?per_page=100"
    return url if page == 1 else f"{url}&page={page}"


def tree_url(login: str = ORG, api: str = API, page: int = 1) -> str:
    url = f"{api}/orgs/{login}/teams?per_page=100"
    return url if page == 1 else f"{url}&page={page}"


THREADS_QUERY = "state=all&sort=created&direction=asc&per_page=100"


def issues_url(repository_id: int, api: str = API, page: int = 1) -> str:
    url = f"{api}/repositories/{repository_id}/issues?{THREADS_QUERY}"
    return url if page == 1 else f"{url}&page={page}"


def pulls_url(repository_id: int, api: str = API, page: int = 1) -> str:
    url = f"{api}/repositories/{repository_id}/pulls?{THREADS_QUERY}"
    return url if page == 1 else f"{url}&page={page}"


def no_threads(*values: dict[str, Any], api: str = API, times: int = 1) -> list[Exchange]:
    """Empty issues and pulls listings (M05-8) of each record that is not disabled."""
    found: list[Exchange] = []
    for value in values:
        if value.get("disabled") is not True:
            found.append(ok(pulls_url(value["id"], api), [], times=times))
            if value.get("has_issues") is not False:
                found.append(ok(issues_url(value["id"], api), [], times=times))
    return found


def link(target: str, rel: str = "next") -> tuple[str, str]:
    return ("Link", f'<{target}>; rel="{rel}"')


def org_object(login: str = ORG, org_id: int = ORG_ID) -> dict[str, Any]:
    return {"login": login, "id": org_id, "type": "Organization"}


def record(
    repository_id: int,
    name: str | None = None,
    *,
    owner: str = ORG,
    owner_id: int = ORG_ID,
    visibility: str | None = "private",
    **extra: Any,
) -> dict[str, Any]:
    """A repository record (listing entry or ``GET /repositories/{id}`` body)."""
    value: dict[str, Any] = {
        "id": repository_id,
        "name": f"synthetic-repo-{repository_id}" if name is None else name,
        "owner": {"login": owner, "id": owner_id, "type": "Organization"},
        "private": visibility != "public",
        "visibility": visibility,
        "disabled": False,
        "archived": False,
        "description": f"Synthetic repository {repository_id}",
        "default_branch": "main",
        "updated_at": "2026-05-01T10:00:00Z",
        "pushed_at": "2026-05-01T10:00:00Z",
        "html_url": f"https://example.test/{owner}/{repository_id}",
    }
    value.update(extra)
    return value


def org_exchanges(
    records: list[dict[str, Any]], login: str = ORG, org_id: int = ORG_ID, api: str = API
) -> list[Exchange]:
    """The organisation object and a one-page repository listing."""
    return [ok(org_url(login, api), org_object(login, org_id)), ok(repos_url(login, api), records)]


def collaborator(user_id: int, pull: bool = True) -> dict[str, Any]:
    return {
        "login": f"synthetic-user-{user_id}",
        "id": user_id,
        "type": "User",
        "role_name": "read" if pull else "custom-none",
        "permissions": {"pull": pull, "push": False, "admin": False},
    }


def repo_team(team_id: int, pull: bool = True) -> dict[str, Any]:
    return {
        "id": team_id,
        "slug": f"synthetic-team-{team_id}",
        "permission": "pull" if pull else "custom-none",
        "permissions": {"pull": pull, "push": False, "admin": False},
    }


def tree_team(team_id: int, parent: int | None = None) -> dict[str, Any]:
    entry: dict[str, Any] = {"id": team_id, "slug": f"synthetic-team-{team_id}"}
    entry["parent"] = None if parent is None else {"id": parent}
    return entry


def inherited(teams: list[dict[str, Any]], tree: list[dict[str, Any]]) -> bool:
    """A team that reads the repository has a team below it in the organisation's ``tree``."""
    reading = {team["id"] for team in teams if team["permissions"]["pull"]}
    return any((entry["parent"] or {}).get("id") in reading for entry in tree)


def permission_exchanges(
    repository_id: int,
    value: dict[str, Any],
    collaborators: list[dict[str, Any]],
    teams: list[dict[str, Any]],
    tree: list[dict[str, Any]] | None = None,
    api: str = API,
    login: str = ORG,
    org_id: int = ORG_ID,
) -> list[Exchange]:
    found = [
        ok(repo_url(repository_id, api), value),
        ok(collaborators_url(repository_id, api), collaborators),
        ok(teams_url(repository_id, api), teams),
    ]
    if tree is not None:
        found += [
            ok(org_url(login, api), org_object(login, org_id)),
            ok(tree_url(login, api), tree),
        ]
        if inherited(teams, tree):  # read twice (M05-24 decision 7)
            found += [ok(tree_url(login, api), tree), ok(teams_url(repository_id, api), teams)]
    return found


@dataclass
class Ticks:
    """A platform clock that moves one minute a call, counts its calls and records how many
    requests had been asked of ``transport`` at each call."""

    now: datetime = START
    calls: int = 0
    transport: ReplayTransport | None = None
    log: list[int] = field(default_factory=list)

    def __call__(self) -> datetime:
        self.calls += 1
        self.log.append(-1 if self.transport is None else len(self.transport.asked))
        value = self.now
        self.now = self.now + timedelta(minutes=1)
        return value


def with_known(source: Source) -> Source:
    """``source`` with an empty known-items view: a repository change needs one (M05-16)."""
    return replace(source, known=KnownItems(source.id, KitView()))


@dataclass
class Run:
    transport: ReplayTransport
    source: Source
    connector: GitHubConnector
    ticks: Ticks
    reads: Reads
    clock: Clock

    def urls(self) -> list[str]:
        return self.transport.urls_asked()

    def later(self) -> None:
        """Past the minute in which a repository's evidence is shared (M05-22)."""
        self.clock.now += EVIDENCE_MAX_AGE + 1


def run(
    exchanges: list[Exchange] | ReplayTransport,
    *,
    settings: dict[str, Any] | None = None,
    max_item_bytes: int | None = None,
    reads: Reads | None = None,
) -> Run:
    transport = exchanges if isinstance(exchanges, ReplayTransport) else ReplayTransport(exchanges)
    source_id = uuid4()
    fetcher = replay_fetcher(transport, source_id=source_id)
    reads = reads or Reads()
    given = config() if settings is None else settings
    limits = SourceLimits() if max_item_bytes is None else SourceLimits(max_item_bytes)
    known = KnownItems(source_id, KitView())  # a repository change needs a view (M05-16)
    source = Source(
        source_id, "github", given, reads.reader(), limits, fetcher=fetcher, known=known
    )
    clock = Clock()
    ticks = Ticks(transport=transport)

    def client(built: Source) -> GitHubClient:
        return GitHubClient(built, clock=clock, sleep=clock.sleep)

    connector = GitHubConnector(now=ticks, client_factory=client, monotonic=clock)
    return Run(transport, source, connector, ticks, reads, clock)


class Served(Protocol):
    """A rig with a replayed API (``Run``, ``git_support.GitRig``)."""

    transport: ReplayTransport


def ref(repository_id: int, given: Served | StubClient | None = None) -> ItemRef:
    """The repository item's ref; with ``given``, at the revision of the record the test serves
    next for it, as a listing of that same state gives it (``permissions`` needs one, M05-18)."""
    value: object = None
    if isinstance(given, StubClient):
        value = given.objects.get(("repositories", repository_id))
    elif given is not None:
        path = f"/repositories/{repository_id}"
        for exchange in given.transport.exchanges:
            if exchange.used < exchange.times and exchange.url.endswith(path):
                value = _decoded(exchange.body)
                break
    found = repos.revision(value) if isinstance(value, dict) else None
    return ItemRef(f"repo/{repository_id}", source_revision=found)


def _decoded(body: object) -> object:
    try:
        return json.loads(body) if isinstance(body, bytes) else None
    except ValueError:
        return None


class StubClient:
    """A client double that answers by path from a mapping (for listings too large to replay)."""

    def __init__(
        self, objects: dict[tuple[Any, ...], Any], listings: dict[tuple[Any, ...], Listing]
    ):
        self.objects = objects
        self.listings = listings
        self.paths: list[tuple[Any, ...]] = []

    async def get_object(
        self, path: tuple[str | int, ...], query: Any = (), *, etag: object = None
    ) -> ApiObject | NotModified:
        self.paths.append(path)
        return ApiObject(self.objects[path], None)

    async def get_listing(
        self, path: tuple[str | int, ...], query: Any = (), *, items_key: str | None = None
    ) -> Listing:
        self.paths.append(path)
        return self.listings[path]


def stub_source(settings: dict[str, Any] | None = None) -> Source:
    given = config() if settings is None else settings
    return with_known(make_source("github", given, Reads().reader()))


def stub_connector(stub: StubClient) -> GitHubConnector:
    return GitHubConnector(now=Ticks(), client_factory=lambda _source: stub)


def entries(
    start: int, count: int, owner_id: int = ORG_ID, **extra: Any
) -> tuple[dict[str, Any], ...]:
    return tuple(record(start + n, owner_id=owner_id, **extra) for n in range(count))


def json_body(value: Any) -> bytes:
    return json.dumps(value).encode("utf-8")


__all__ = ["answer", "ok"]
