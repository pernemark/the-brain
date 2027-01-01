"""The contract-kit scenario of the GitHub connector (M05-6 criteria 2 and 4). Synthetic.

The expected ids and principals are written here by hand, never computed with the connector's
code. Each step moves ``updated_at`` of every repository and thread (decision 4).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from uuid import UUID, uuid4

from brain.core.connector_api import MAX_TITLE_BYTES, SecretReader, Source, SourceLimits
from brain.testing.connector_contract import Scenario, Step
from brain.testing.connector_contract_limit import LimitSwitch
from brain.testing.fake_fetch import FAKE_PUBLIC_ADDRESS, replay_fetcher
from brain.testing.fake_git import local_mirrors
from tests.connectors.github.org_fake import (
    ALPHA,
    BETA,
    DELTA,
    EPSILON,
    ETA,
    GAMMA,
    ORG,
    ORG2,
    ZETA,
    GitHubModel,
    OrgTransport,
    Thread,
)
from tests.connectors.github.org_git import LIMIT, LONG_DIGEST, Remotes
from tests.connectors.github.sync_support import config

ORGS = ((ORG, 500), (ORG2, 600))
NOTES_ID = f"repo/{ALPHA}/file/docs/caf%C3%A9%20notes.md"
LONG_ID = f"repo/{ALPHA}/file-sha256/{LONG_DIGEST}"


def alpha_file(name: str) -> str:
    return f"repo/{ALPHA}/file/{name}"


README, GONE, BIG = alpha_file("README.md"), alpha_file("gone.md"), alpha_file("big.bin")
FIRST_FILES = (README, alpha_file("data.bin"), NOTES_ID, alpha_file("move.md"), GONE)


def user(n: int) -> str:
    return f"github:user/github.com/{n}"


def team(n: int) -> str:
    return f"github:team/github.com/{n}"


def evidence() -> dict[int, frozenset[str]]:
    """Each repository's principals at the start."""
    return {
        ALPHA: frozenset({user(7), user(8), team(10), team(11)}),
        BETA: frozenset({"public"}),
        GAMMA: frozenset({user(7), "github:org-members/github.com/500"}),
        DELTA: frozenset({user(8)}),
        EPSILON: frozenset(),
        ETA: frozenset({"public"}),
        ZETA: frozenset({user(7), team(30)}),
    }


def repo_of(external_id: str) -> int:
    return int(external_id.split("/")[1])


def source(
    transport: OrgTransport,
    remotes: Remotes,
    root: object,
    settings: dict[str, object],
    secrets: SecretReader,
    source_id: UUID | None = None,
) -> Source:
    source_id = source_id or uuid4()
    fetcher = replay_fetcher(
        transport, source_id=source_id, answers={"api.github.com": (FAKE_PUBLIC_ADDRESS,)}
    )
    mirrors = local_mirrors(source_id, root, remotes.urls)  # type: ignore[arg-type]
    return Source(source_id, "github", settings, secrets, SourceLimits(LIMIT), fetcher, mirrors)


def token_settings() -> dict[str, object]:
    return config(orgs=ORGS)


@dataclass
class World:
    model: GitHubModel
    remotes: Remotes
    live: set[str] = field(default_factory=set)
    want: dict[int, frozenset[str]] = field(default_factory=evidence)

    def items(self, repository_id: int) -> list[str]:
        return sorted(i for i in self.live if repo_of(i) == repository_id)

    def repo_ids(self) -> list[str]:
        return [f"repo/{n}" for n in self.model.repos]

    def threads(self) -> list[str]:
        return [
            f"repo/{repo.id}/{t.kind}/{n}"
            for repo in self.model.repos.values()
            if not repo.disabled
            for n, t in repo.threads.items()
        ]

    def commit(self, repository_id: int, sha: str) -> str:
        return f"repo/{repository_id}/commit/{sha}"


@dataclass
class Plan:
    """One step: ``apply`` changes the model, ``head`` names ``alpha``'s new head; the rest is
    what must then hold. ``rewritten`` names heads of ``alpha`` whose commit the history of the
    new head no longer has: their items are not reported deleted and their evidence stands, but
    the source no longer gives them (``docs/work/M05-24.md`` decision 1)."""

    name: str
    apply: Callable[[World], None] = lambda w: None
    head: str | None = None
    added: Callable[[World], Iterable[str]] = lambda w: ()
    deleted: tuple[str, ...] = ()
    unknown: int | None = None
    denied: int | None = None
    too_large: tuple[str, ...] = ()
    rewritten: tuple[str, ...] = ()
    retitled: tuple[str, ...] = ()


def _retitle(w: World) -> None:
    w.model.repos[ALPHA].threads[1].title = "another title"


def link_without_commit(link: str) -> str:
    """A file's link names the commit it was read at, which path and revision do not
    (kit rule ``ref-names``)."""
    return re.sub(r"/blob/(?:[0-9a-f]{40}|[0-9a-f]{64})/", "/blob/", link)


RETITLED = f"repo/{ALPHA}/issue/1"
_REWRITTEN = ("big", "again")  # gone once "main" is forced back to "edit"


def _initial_items(w: World) -> list[str]:
    commits = [w.commit(n, sha) for n, sha in w.remotes.heads.items() if n != EPSILON]
    files = [f"repo/{n}/file/README.md" for n in (BETA, GAMMA, DELTA, ETA, ZETA)]
    return [*w.repo_ids(), *w.threads(), *FIRST_FILES, *files, *commits]


def _edit_items(w: World) -> list[str]:
    commit = w.commit(ALPHA, w.remotes.alpha["edit"])
    return [README, alpha_file("added.md"), alpha_file("moved.md"), commit]


def _revoke(w: World) -> None:
    w.model.repos[ALPHA].teams = []
    w.want[ALPHA] = frozenset({user(7), user(8)})
    beta = w.model.repos[BETA]
    beta.visibility, beta.collaborators = "private", [9]
    w.want[BETA] = frozenset({user(9)})


def _unknown(w: World) -> None:
    w.model.teams_404.add(ZETA)


def _denied(w: World) -> None:
    w.model.teams_404.clear()
    w.model.record_403.add(ETA)
    w.model.repos[ETA].disabled = True


def _again(w: World) -> None:
    w.model.record_403.clear()
    w.model.repos[ETA].disabled = False


def _rule_18(w: World) -> None:
    titles = ("nul\x00title", "lone \ud800 surrogate", "x" * (MAX_TITLE_BYTES + 100))
    for number, title in zip((3, 4, 5), titles, strict=True):
        w.model.repos[ALPHA].threads[number] = Thread("issue", title)


def _rule_18_items(w: World) -> list[str]:
    return [f"repo/{ALPHA}/issue/{n}" for n in (3, 4, 5)]


def _commit_of(name: str) -> Callable[[World], list[str]]:
    return lambda w: [w.commit(ALPHA, w.remotes.alpha[name])]


INITIAL = Plan("initial", head="first", added=_initial_items)
EDIT = Plan("edit", head="edit", added=_edit_items, deleted=(alpha_file("move.md"), GONE))
TOO_LARGE = Plan(
    "too large", head="big", added=lambda w: [BIG, *_commit_of("big")(w)], too_large=(BIG,)
)
PLANS = (
    INITIAL,
    EDIT,
    TOO_LARGE,
    Plan("revoke", _revoke, too_large=(BIG,)),
    Plan("unknown", _unknown, unknown=ZETA, too_large=(BIG,)),
    Plan("denied", _denied, denied=ETA, too_large=(BIG,)),
    Plan(
        "re-add",
        _again,
        head="again",
        added=lambda w: [GONE, *_commit_of("again")(w)],
        too_large=(BIG,),
    ),
    Plan("reset", head="edit", deleted=(GONE, BIG), rewritten=_REWRITTEN),
    Plan("rule 18", _rule_18, added=_rule_18_items, rewritten=_REWRITTEN),
    Plan("retitle", _retitle, retitled=(RETITLED,), rewritten=_REWRITTEN),
    Plan(
        "final",
        head="final",
        added=_commit_of("final"),
        deleted=(alpha_file("added.md"),),
        rewritten=_REWRITTEN,
    ),
)
APP_PLANS = (
    INITIAL,
    EDIT,
    TOO_LARGE,
    Plan("retitle", _retitle, retitled=(RETITLED,), too_large=(BIG,)),
    Plan(
        "final",
        head="final_big",
        added=_commit_of("final_big"),
        deleted=(alpha_file("added.md"),),
        too_large=(BIG,),
    ),
)


def _step(world: World, expected: World, plan: Plan) -> Step:
    """The step of ``plan``; ``expected`` is a scratch world that has run it, for the values."""
    before = {i: expected.want[repo_of(i)] for i in expected.live}
    added = list(plan.added(expected))
    expected.live.update(added)
    expected.live.difference_update(plan.deleted)
    principals = {i: expected.want[repo_of(i)] for i in expected.live}
    unknown: list[str] = []
    denied: list[str] = []
    if plan.unknown is not None:
        unknown = expected.items(plan.unknown)
        for external_id in unknown:
            del principals[external_id]
    if plan.denied is not None:  # their evidence as before: none may be returned
        denied = expected.items(plan.denied)
        principals |= {i: before[i] for i in denied}
    expect = dict.fromkeys(added, "added") | dict.fromkeys(plan.deleted, "deleted")

    def apply() -> None:
        world.model.touch()
        plan.apply(world)
        if plan.head is not None:
            world.remotes.push(ALPHA, world.remotes.alpha[plan.head])

    return Step(
        plan.name,
        apply,
        expect=expect,
        principals=principals,
        unknown=frozenset(unknown),
        denied=frozenset(denied),
        too_large=frozenset(plan.too_large),
        retitled=frozenset(plan.retitled),
        # the kit's one way to say that still_gives may answer either way
        failing=frozenset(world.commit(ALPHA, world.remotes.alpha[n]) for n in plan.rewritten),
    )


def limit_switch(transport: OrgTransport) -> LimitSwitch:
    """The limit answers every request, the installation token's included, while it is on."""

    def limit(on: bool) -> Callable[[], None]:
        return lambda: setattr(transport, "limited", (lambda _url: True) if on else None)

    return LimitSwitch(limit(True), limit(False))


def scenario(
    world: World,
    built: Source,
    plans: tuple[Plan, ...] = PLANS,
    *,
    snapshot: bool = True,
    transport: OrgTransport | None = None,
) -> Scenario:
    """With ``transport``, the kit also turns on a rate limit of the whole source at the end."""
    scratch = World(GitHubModel(), world.remotes)  # never pushes: only its model changes
    steps = []
    for plan in plans:
        plan.apply(scratch)
        steps.append(_step(world, scratch, plan))
    switch = None if transport is None else limit_switch(transport)
    return Scenario(
        built,
        steps,
        snapshot=snapshot,
        rate_limit=switch,
        link_without_version=link_without_commit,
    )
