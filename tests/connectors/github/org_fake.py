"""A stateful synthetic GitHub for the M05-6 tests: the REST API of two organisations.

One in-memory model, changed by the scenario's steps; every resource the connector reads is
answered from it through the replay transport, with JSON, ``ETag``, rate-limit and ``Link``
paging headers. URLs are read and built here, never with the connector's own code. Everything is
hand-written and synthetic, recorded from no account: organisations ``synthetic-org`` (500) and
``synthetic-org-2`` (600), made-up ids, logins and tokens. ``api.github.com`` is replayed and
never reached. Git content is in ``org_git``.
"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from brain.core.fetch_adapters import Hop
from brain.core.fetch_values import authorization
from brain.testing.fake_fetch import Exchange, Replayed, ReplayTransport
from tests.connectors.github.rest_support import JSON, TOKEN
from tests.connectors.github.sync_support import collaborator, record, repo_team, tree_team
from tests.connectors.github.thread_support import comment, issue, pull, pull_in_issues

ORG, ORG2 = "synthetic-org", "synthetic-org-2"
ELSEWHERE = "synthetic-org-9"  # not configured: where a repository is transferred to
ORG_IDS = {ORG: 500, ORG2: 600, ELSEWHERE: 900}
ALPHA, BETA, GAMMA, DELTA, EPSILON, ETA, ZETA = 1001, 1002, 1003, 1004, 1005, 1006, 2001
PAGE = 2  # entries per page, so that every listing of three or more pages
FETCHING: ContextVar[bool] = ContextVar("fetching", default=False)  # set while ``fetch`` runs
Json = Any
Answer = tuple[int, Json]


@dataclass
class Thread:
    kind: str  # "issue" or "pull"
    title: str
    comments: int = 1
    body: str | None = None  # None: the made-up body of ``thread_support``
    texts: tuple[str, ...] = ()  # the comment bodies; without them ``comments`` made-up ones
    fields: dict[str, Any] = field(default_factory=dict)  # of its listing entry and its record
    listed: dict[str, Any] = field(default_factory=dict)  # of its listing entry alone


@dataclass
class Repo:
    id: int
    name: str
    owner: str = ORG
    visibility: str = "private"
    archived: bool = False
    disabled: bool = False
    has_issues: bool = True
    default_branch: str = "main"
    collaborators: list[int] = field(default_factory=list)
    teams: list[int] = field(default_factory=list)
    threads: dict[int, Thread] = field(default_factory=dict)


def _repositories() -> dict[int, Repo]:
    alpha = Repo(ALPHA, "alpha", collaborators=[7, 8], teams=[10])
    alpha.threads = {
        1: Thread("issue", "Synthetic issue", comments=3),
        2: Thread("pull", "Synthetic pull request"),
    }
    repos = [
        alpha,
        Repo(BETA, "beta", visibility="public"),
        Repo(GAMMA, "gamma", visibility="internal", collaborators=[7]),
        Repo(DELTA, "delta", archived=True, collaborators=[8]),
        Repo(EPSILON, "epsilon", disabled=True),
        Repo(ETA, "eta", visibility="public", threads={1: Thread("issue", "Synthetic eta")}),
        Repo(ZETA, "zeta", owner=ORG2, collaborators=[7], teams=[30]),
    ]
    repos[-1].threads = {1: Thread("issue", "Synthetic zeta")}
    return {repo.id: repo for repo in repos}


class GitHubModel:
    """The organisations, their repositories and teams, and what the steps change."""

    def __init__(self) -> None:
        self.repos = _repositories()
        self.org_ids = dict(ORG_IDS)
        # organisation -> {team id: parent id}
        self.tree: dict[str, dict[int, int | None]] = {
            ORG: {10: None, 11: 10, 20: None},
            ORG2: {30: None},
        }
        self.tick = 0
        self.record_403: set[int] = set()
        # listed, while the record and everything under it answers 404: always, or in ``fetch``
        self.record_404: set[int] = set()
        self.fetch_404: set[int] = set()
        # listed, while the record and everything under it answers 403 (M05-23)
        self.denied: set[int] = set()
        self.teams_404: set[int] = set()
        # listed, while their own record answers 404: (repository id, number)
        self.thread_404: set[tuple[int, int]] = set()
        # fields of a repository changed in its listing entry and its record, or in the record only
        self.changed: dict[int, dict[str, Any]] = {}
        self.record_changed: dict[int, dict[str, Any]] = {}
        self.once: dict[int, int] = {}  # the status of the record's next answer
        self.broken_listing: str | None = None  # its second page answers 404
        self.minted: list[str] = []
        # the bare repository of each id (``org_git.build``), and what a comparison answers
        self.git: dict[int, Path] = {}
        self.tip_changed: dict[str, Any] = {}  # of the first commit; None: left out
        self.compared: Answer | None = None

    def touch(self) -> None:
        """Move ``updated_at`` of every repository and thread (M05-6 decision 4)."""
        self.tick += 1

    def stamp(self) -> str:
        return f"2026-05-01T10:00:{self.tick:02d}Z"

    def record(self, repo: Repo) -> dict[str, Any]:
        value = record(
            repo.id,
            repo.name,
            owner=repo.owner,
            owner_id=self.org_ids[repo.owner],
            visibility=repo.visibility,
            archived=repo.archived,
            disabled=repo.disabled,
            has_issues=repo.has_issues,
            default_branch=repo.default_branch,
            updated_at=self.stamp(),
            pushed_at=self.stamp(),
        )
        return value | self.changed.get(repo.id, {})

    def new_login(self, old: str, new: str) -> None:
        """The organisation ``old`` has the login ``new`` from now on."""
        self.org_ids[new] = self.org_ids.pop(old)
        self.tree[new] = self.tree.pop(old)
        for repo in self.repos.values():
            repo.owner = new if repo.owner == old else repo.owner

    # --- threads ------------------------------------------------------------------------------

    def _thread(self, repo: Repo, number: int) -> dict[str, Any]:
        thread = repo.threads[number]
        names = {"owner": repo.owner, "name": repo.name}
        given: dict[str, Any] = {"title": thread.title, "updated_at": self.stamp()}
        if thread.body is not None:
            given["body"] = thread.body
        given |= thread.fields
        if thread.kind == "pull":
            value = pull(number, repo.id, **names, **given)
            stated = {"owner": {"login": repo.owner, "id": self.org_ids[repo.owner]}}
            value["base"]["repo"] |= stated | {"disabled": repo.disabled}
            return value
        return issue(number, **names, **given)

    def _listed_issues(self, repo: Repo) -> list[dict[str, Any]]:
        names = {"owner": repo.owner, "name": repo.name, "updated_at": self.stamp()}
        return [
            pull_in_issues(number, **names)
            if t.kind == "pull"
            else self._thread(repo, number) | t.listed
            for number, t in sorted(repo.threads.items())
        ]

    def _comments(self, repo: Repo, number: int) -> list[dict[str, Any]]:
        url = f"https://api.github.com/repos/{repo.owner}/{repo.name}/issues/{number}"
        thread = repo.threads[number]
        texts = thread.texts or [f"Synthetic comment {n}" for n in range(1, thread.comments + 1)]
        return [comment(url, n, text) for n, text in enumerate(texts, start=1)]

    # --- routes -------------------------------------------------------------------------------

    def get(self, path: str) -> Answer | list[Json]:
        """``(status, object)``, or the whole listing to be paged."""
        found = re.fullmatch(r"/orgs/([^/]+)(/repos|/teams)?", path)
        if found is not None:
            return self._organisation(found.group(1), found.group(2))
        found = re.fullmatch(r"/repositories/(\d+)(/.*)?", path)
        if found is None:
            return 404, {}
        repo = self.repos.get(int(found.group(1)))
        if repo is None or repo.id in self.record_404:
            return 404, {}
        if repo.id in self.denied:
            return 403, {}
        if repo.id in self.fetch_404 and FETCHING.get():
            return 404, {}
        return self._repository(repo, found.group(2) or "")

    def _organisation(self, login: str, rest: str | None) -> Answer | list[Json]:
        if login not in self.org_ids:
            return 404, {}
        if rest is None:
            return 200, {"login": login, "id": self.org_ids[login], "type": "Organization"}
        if rest == "/teams":
            return [tree_team(team, parent) for team, parent in self.tree[login].items()]
        return [self.record(r) for _, r in sorted(self.repos.items()) if r.owner == login]

    def _repository(self, repo: Repo, rest: str) -> Answer | list[Json]:
        if rest == "":
            if repo.id in self.once:
                return self.once.pop(repo.id), {}
            if repo.id in self.record_403:
                return 403, {}
            return 200, self.record(repo) | self.record_changed.get(repo.id, {})
        if rest == "/commits":
            tip = self.tip(repo)
            # as GitHub: a repository without a commit is a conflict, not a listing
            if tip is None:
                return 409, {}
            url = f"https://api.github.com/repos/{repo.owner}/{repo.name}/commits/{tip}"
            entry = {"sha": tip, "url": url} | self.tip_changed
            return 200, [{k: v for k, v in entry.items() if v is not None}]
        if rest.startswith("/compare/"):
            return self.compared or self._compare(repo, rest.removeprefix("/compare/"))
        if rest == "/collaborators":
            return [collaborator(user) for user in repo.collaborators]
        if rest == "/teams":
            if repo.id in self.teams_404:
                return 404, {}
            return [repo_team(team) for team in repo.teams]
        if rest == "/issues":
            return self._listed_issues(repo)
        if rest == "/pulls":
            return [
                self._thread(repo, n) | t.listed
                for n, t in sorted(repo.threads.items())
                if t.kind == "pull"
            ]
        found = re.fullmatch(r"/(issues|pulls)/(\d+)(/comments)?", rest)
        if found is None or int(found.group(2)) not in repo.threads:
            return 404, {}
        number = int(found.group(2))
        if (repo.id, number) in self.thread_404:
            return 404, {}
        if found.group(3):
            return self._comments(repo, number)
        return 200, self._thread(repo, number)

    # --- history ------------------------------------------------------------------------------

    def _git(self, repo: Repo, *args: str) -> tuple[int, str]:
        env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "HOME": "/nonexistent"}
        command = ["/usr/bin/git", f"--git-dir={self.git[repo.id]}", *args]
        done = subprocess.run(command, env=env, capture_output=True, check=False)
        return done.returncode, done.stdout.decode().strip()

    def tip(self, repo: Repo) -> str | None:
        """The head of the default branch in the real repository, None when it has none."""
        ref = f"refs/heads/{repo.default_branch}^{{commit}}"
        status, sha = self._git(repo, "rev-parse", "--verify", "--quiet", ref)
        return sha if status == 0 else None

    def _compare(self, repo: Repo, names: str) -> Answer:
        """``base...head`` as GitHub words it, worked out from the real commits."""
        base, dots, head = names.partition("...")
        if not dots:
            return 404, {}
        for sha in (base, head):
            if self._git(repo, "cat-file", "-e", f"{sha}^{{commit}}")[0]:
                return 404, {}
        if base == head:
            return 200, {"status": "identical"}
        if not self._git(repo, "merge-base", "--is-ancestor", base, head)[0]:
            return 200, {"status": "ahead"}
        if not self._git(repo, "merge-base", "--is-ancestor", head, base)[0]:
            return 200, {"status": "behind"}
        return 200, {"status": "diverged"}

    def mint(self) -> Answer:
        token = f"synthetic-installation-token-{len(self.minted) + 1:04d}"
        self.minted.append(token)
        expires = datetime.fromtimestamp(time.time() + 3600, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return 201, {"token": token, "expires_at": expires}


class OrgTransport(ReplayTransport):
    """The replay transport over the model: each request's exchange is built when it is asked."""

    def __init__(self, model: GitHubModel) -> None:
        super().__init__([])
        self.model = model
        self.hook: Callable[[str], Awaitable[None]] | None = None
        self.page = PAGE
        self.limited: Callable[[str], bool] | None = None  # which requests meet the rate limit

    def _answer(self, hop: Hop) -> tuple[int, tuple[tuple[str, str], ...], bytes]:
        url = urlsplit(hop.url.text)
        headers: tuple[tuple[str, str], ...] = (
            *JSON,
            ("ETag", '"synthetic"'),
            ("x-ratelimit-remaining", "4999"),
        )
        if self.limited is not None and self.limited(hop.url.text):  # a token request too
            reset = str(int(time.time()) + 3600)
            return 403, (*JSON, ("x-ratelimit-remaining", "0"), ("x-ratelimit-reset", reset)), b"{}"
        if hop.method == "POST":
            if not re.fullmatch(r"/app/installations/2002/access_tokens", url.path):
                return 404, headers, b"{}"
            status, value = self.model.mint()
            return status, headers, json.dumps(value).encode()
        sent = None if hop.credential is None else authorization(hop.credential)
        if sent not in {f"Bearer {token}" for token in (TOKEN, *self.model.minted)}:
            return 401, headers, b"{}"
        found = self.model.get(url.path)
        if isinstance(found, tuple):
            return found[0], headers, json.dumps(found[1]).encode()
        query = dict(parse_qsl(url.query))
        page = int(query.get("page", "1"))
        login = url.path.split("/")[2] if url.path.startswith("/orgs/") else None
        if page > 1 and login == self.model.broken_listing and url.path.endswith("/repos"):
            return 404, headers, b"{}"
        if page * self.page < len(found):
            kept = "&".join(f"{k}={v}" for k, v in query.items() if k != "page")
            target = f"https://{url.netloc}{url.path}?{kept}&page={page + 1}"
            headers += (("Link", f'<{target}>; rel="next"'),)
        return 200, headers, json.dumps(found[(page - 1) * self.page : page * self.page]).encode()

    async def send(self, hop: Hop) -> Replayed:
        await asyncio.sleep(0)
        if self.hook is not None:
            await self.hook(hop.url.text)
        status, headers, body = self._answer(hop)
        self.exchanges = [Exchange(hop.method, hop.url.text, status, headers, body)]
        return await super().send(hop)
