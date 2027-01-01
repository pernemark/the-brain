"""M05-13 criterion 4: the contract kit over deleted files (``deleted-not-present``,
``live-not-gone``), unedited.

``run_contract`` over one private repository, ``snapshot = True``: every step changes the
synthetic repository (through the real mirror store's local transport) and moves the record's
``updated_at`` in the replayed API. The steps: initial files; delete a file and a ``file-sha256``
path; add the file again; reset the branch to the head that deleted it; a final change. The full
organisation scenario is M05-6's. Synthetic data only.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from brain.connectors.github import GitHubClient, GitHubConnector
from brain.connectors.github import git_path_policy as paths
from brain.core.connector_api import KnownItems
from brain.testing.connector_contract import Scenario, Step, run_contract
from brain.testing.fake_fetch import Exchange, ReplayTransport
from brain.testing.fake_git import add_commits
from tests.connectors.github.git_support import (
    git,  # noqa: F401
    git_run,
    git_url,
    name_of,
    repository,
    served,
)
from tests.connectors.github.kit_scenario import link_without_commit
from tests.connectors.github.sync_support import (
    Ticks,
    collaborator,
    collaborators_url,
    ok,
    record,
    repo_url,
    teams_url,
)

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]
LONG = b"long-" + b"x" * 2100 + b".txt"  # over the id bound: a ``file-sha256`` item
READER = frozenset({"github:user/github.com/7"})
X = paths.file_id(1001, b"x.md")
A = paths.file_id(1001, b"a.md")
Z = paths.file_id(1001, b"z.md")
DIGEST = paths.digest_id(1001, LONG)
COMMITS = f"https://api.github.com/repos/synthetic-org/{name_of(1001)}/commits"


def title_of_path(path: str) -> str:
    """How each path here settles its title, so that no step can change a title alone (kit rule
    ``ref-names``): a repository's path is its name; a commit's names its id, which settles the
    message (every commit here has the stand-in's one message); a file's ends in its name."""
    if "/commit/" in path:
        return "synthetic commit"
    return path if path.count("/") == 1 else path.rsplit("/", 1)[-1]


def api(step: int, head: str) -> list[Exchange]:
    """The API at ``step``, the branch at ``head``: the record's ``updated_at`` moves every step."""
    value = record(1001, updated_at=f"2026-05-0{step}T10:00:00Z")
    return [
        *served(value, times=500),
        ok(collaborators_url(1001), [collaborator(7)], times=500),
        ok(teams_url(1001), [], times=500),
        ok(  # still_gives
            repo_url(1001) + "/commits?per_page=1",
            [{"sha": head, "url": f"{COMMITS}/{head}"}],
            times=500,
        ),
    ]


def _point(remote: Path, head: str) -> None:
    env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(remote)}
    command = ["/usr/bin/git", f"--git-dir={remote}", "update-ref", "refs/heads/main", head]
    subprocess.run(command, env=env, capture_output=True, check=True)


async def test_deleted_files_pass_kit(tmp_path: Path) -> None:
    remote = tmp_path / "1001.git"
    # every head the steps move to, built first: a commit's id is needed to script the steps
    (first,) = await repository(remote, [{b"x.md": b"x\n", b"a.md": b"a\n", LONG: b"long\n"}])
    (deleted,) = await add_commits(remote, [{b"x.md": None, LONG: None}])
    (added,) = await add_commits(remote, [{b"x.md": b"x again\n"}])
    _point(remote, deleted)
    (last,) = await add_commits(remote, [{b"z.md": b"z\n"}])
    _point(remote, first)
    transport = ReplayTransport(api(1, first))
    made: list[tuple[Callable[[Any], GitHubClient], Ticks]] = []

    def capture(client: Callable[[Any], GitHubClient], ticks: Ticks) -> GitHubConnector:
        made.append((client, ticks))
        return GitHubConnector(now=ticks, client_factory=client)

    built = git_run(
        tmp_path, transport, {git_url(name_of(1001)): remote}, connector=capture, source_id=uuid4()
    )
    client, ticks = made[0]

    def make() -> GitHubConnector:
        return GitHubConnector(now=ticks, client_factory=client)

    def moved(step: int, head: str) -> Callable[[], None]:
        def apply() -> None:
            transport.exchanges = api(step, head)
            _point(remote, head)

        return apply

    # the reset takes "added" out of the history: its commit item is not reported deleted and
    # stays, but GitHub no longer gives it (``docs/work/M05-24.md`` decision 1)
    gone = frozenset({paths.commit_id(1001, added)})
    steps = [
        Step("initial", lambda: None, {X: "added", A: "added"}, {X: READER, A: READER}),
        Step("delete", moved(2, deleted), {X: "deleted", DIGEST: "deleted"}, {A: READER}),
        Step("again", moved(3, added), {X: "added"}, {X: READER, A: READER}),
        Step("reset", moved(4, deleted), {X: "deleted"}, {A: READER}, failing=gone),
        Step("final", moved(5, last), {Z: "added"}, {A: READER, Z: READER}, failing=gone),
    ]
    source = replace(built.source, known=KnownItems())  # the kit gives its own view
    given = Scenario(
        source,
        steps,
        snapshot=True,
        link_without_version=link_without_commit,
        title_of_path=title_of_path,
    )
    report = await run_contract(make, given)
    assert report.left_deleted >= 1
    assert report.fetched > 0
    assert report.evidence > 0
    assert {"added", "deleted"} <= report.kinds
