"""The contract-kit scenario of M06-7 decision 3, on the stateful site. Synthetic.

The stamp rule: with ``t_j = T0 + 72h * j`` the injected clock of step ``j``, step 1 stamps its
changes ``t_1 - 48h`` and a step ``k >= 3`` that moves an ``updated`` stamps ``t_(k-1) - 48h``,
inside ``[t_(k-2) - 36h, t_(k-1) - 36h)``: read by its own pass and never again. Step 2 moves none.
Every step that moves an issue's ``updated`` also edits each comment the issue keeps.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from brain.connectors.jira.connector import JiraConnector
from brain.core.connector_api import MAX_TITLE_BYTES, Source
from brain.testing.connector_contract import Scenario, Step
from brain.testing.connector_contract_limit import LimitSwitch

from .model import T0, Model
from .server import group, source, user
from .site import ALL_ITEMS, LiveTransport, SiteReads, SourceLimit, live, small_site

LIMIT = 2 * MAX_TITLE_BYTES  # max_item_bytes of the scenario's source
HOUR = timedelta(hours=1)


def t(step: int) -> datetime:
    return T0 + 72 * step * HOUR


def stamp_of(step: int) -> datetime:
    """The ``updated`` of step ``step``'s changes (1-based)."""
    return t(max(step - 1, 1)) - 48 * HOUR


@dataclass
class Ticks:
    now: datetime = T0

    def __call__(self) -> datetime:
        return self.now


def groups(*names: str) -> set[str]:
    return {group(name) for name in names}


def alpha(devs: str = "devs") -> frozenset[str]:
    """An unsecured, unrestricted item of ALPHA."""
    return frozenset(groups("staff", devs) | {user("u-dan")})


BETA = frozenset(groups("staff", "ops"))
SECURED = frozenset(groups("devs") | {user("u-dan")})
MIXED = frozenset({user("u-ann"), user("u-cat")})  # comment 30002, restricted to testers
ROLE_ONLY = frozenset(groups("devs"))  # comment 30003, restricted to the role
IN_BETA = ("project:10001", "21001", "21002", "comment:31001", "20007", "comment:30007")
RULE_18 = ("20011", "20012", "20013")


def initial_want() -> dict[str, frozenset[str]]:
    want = dict.fromkeys(ALL_ITEMS, alpha())
    want.update(dict.fromkeys(("project:10001", "21001", "21002", "comment:31001"), BETA))
    want.update(dict.fromkeys(("20004", "comment:30004"), SECURED))
    want["comment:30002"] = MIXED
    want["comment:30003"] = ROLE_ONLY
    return want


@dataclass
class World:
    """The model, the reads, the clock and the running expected evidence of the scenario."""

    ticks: Ticks = field(default_factory=Ticks)
    stamp: Ticks = field(default_factory=Ticks)
    want: dict[str, frozenset[str]] = field(default_factory=dict)
    unknown: set[str] = field(default_factory=set)
    denied: set[str] = field(default_factory=set)
    too_large: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.stamp.now = stamp_of(1)
        self.model: Model = small_site(self.stamp)
        self.reads = SiteReads(self.model, self.ticks)
        self.transport: LiveTransport = live(self.model)

    def make_connector(self) -> JiraConnector:
        return JiraConnector(self.reads, self.ticks)

    def source(self) -> Source:
        return source(self.transport, *self.model.configured, limit=LIMIT)

    def comments(self) -> set[str]:
        return {f"comment:{n}" for ticket in self.model.issues.values() for n in ticket.comments}


Expect = tuple[str, ...]


@dataclass(frozen=True)
class Action:
    name: str
    apply: Callable[[World], None]
    expect: Expect = ()


def _initial(w: World) -> None:
    w.want.update(initial_want())


def _role_user(w: World) -> None:
    w.model.projects["10000"].role_users.append("u-fay")  # dropped: never wider


def _role_group(w: World) -> None:
    w.model.projects["10000"].role_groups.append("leads")
    changed = [k for k, v in w.want.items() if v == alpha()]
    w.want.update(dict.fromkeys(changed, alpha() | groups("leads")))
    w.want["comment:30003"] = frozenset(groups("devs", "leads"))


def _role_revoke(w: World) -> None:
    w.model.projects["10000"].role_groups.remove("leads")
    changed = [k for k, v in w.want.items() if v == alpha() | groups("leads")]
    w.want.update(dict.fromkeys(changed, alpha()))
    w.want["comment:30003"] = ROLE_ONLY


def _edit(w: World) -> None:
    w.model.edit("20001")


def _level_set(w: World) -> None:
    w.model.secure("20005", "100")
    w.want.update(dict.fromkeys(("20005", "comment:30005"), SECURED))


def _level_cleared(w: World) -> None:
    w.model.secure("20005", None)
    w.want.update(dict.fromkeys(("20005", "comment:30005"), alpha()))


def _comment_restricted(w: World) -> None:
    w.model.restrict("20006", "30006", ("group", "staff"))
    w.want["comment:30006"] = frozenset(groups("staff"))


def _move(w: World) -> None:
    w.model.move("20007", "10001", "BETA-3")
    w.want.update(dict.fromkeys(("20007", "comment:30007"), BETA))


def _deactivate(w: World) -> None:
    w.model.active["u-dan"] = False
    w.want.update({k: v - {user("u-dan")} for k, v in w.want.items()})


def _rename(w: World) -> None:
    w.model.rename_group("devs", "builders")
    old, new = group("devs"), group("builders")
    w.want.update({k: frozenset(new if p == old else p for p in v) for k, v in w.want.items()})


def _unknown(w: World) -> None:
    w.model.no_scheme.add("10001")
    w.unknown.update(IN_BETA)
    for ident in IN_BETA:
        w.want.pop(ident)
    w.model.cut["staff"] = ["u-bob"]  # u-cat falls out of the staff listing
    w.want["comment:30002"] = frozenset({user("u-ann")})


def _denied(w: World) -> None:
    w.model.no_scheme.clear()
    w.model.cut.clear()
    w.unknown.clear()
    w.want.update(dict.fromkeys(IN_BETA, BETA))
    w.want["comment:30002"] = MIXED
    w.model.denied.add("20008")
    w.denied.add("20008")
    w.unknown.add("20008")
    del w.want["20008"]


def _too_large(w: World) -> None:
    w.model.denied.clear()
    w.denied.clear()
    w.unknown.clear()
    w.want["20008"] = alpha("builders") - {user("u-dan")}
    w.model.add("20010", "10000", "ALPHA-10", description="x" * (LIMIT + 1))
    w.too_large.add("20010")
    w.want["20010"] = w.want["20008"]


def _rule_18(w: World) -> None:
    summaries = ("nul\x00summary", "lone \ud800 surrogate", "x" * (MAX_TITLE_BYTES + 100))
    for number, (ident, summary) in enumerate(zip(RULE_18, summaries, strict=True), start=11):
        w.model.add(ident, "10000", f"ALPHA-{number}", summary=summary)
        w.want[ident] = w.want["20008"]


def _final(w: World) -> None:
    w.model.delete("20009")
    del w.want["20009"], w.want["comment:30009"]


INITIAL = Action("initial", _initial, tuple(i for i in ALL_ITEMS if i not in (
    "project:10000",
    "project:10001",
)))  # fmt: skip
EDIT = Action("edit", _edit, ("20001", "comment:30001", "comment:30002"))
MOVE = Action("move", _move, ("20007", "comment:30007"))
ACTIONS = (
    INITIAL,
    Action("role-user", _role_user),
    Action("role-group", _role_group),
    Action("role-revoke", _role_revoke),
    EDIT,
    Action("level-set", _level_set, ("20005", "comment:30005")),
    Action("level-cleared", _level_cleared, ("20005", "comment:30005")),
    Action("comment-restricted", _comment_restricted, ("20006", "comment:30006")),
    MOVE,
    Action("deactivate", _deactivate),
    Action("rename", _rename),
    Action("unknown", _unknown),
    Action("denied", _denied),
    Action("too-large", _too_large, ("20010",)),
    Action("rule-18", _rule_18, RULE_18),
    Action("final", _final),
)


def scenario(
    world: World,
    actions: tuple[Action, ...] = ACTIONS,
    *,
    snapshot: bool = True,
    stamp: Callable[[int, str], datetime] = lambda step, name: stamp_of(step),
) -> Scenario:
    """The steps of ``actions``, each stamped by ``stamp(step, name)`` (step 1-based).

    A kit step's expectations are fixed values taken after its action, so each step runs its
    action on a scratch world first and then again on the real one. The limit answers every request
    with 429 and a wait that the connector does not sleep (M06-10)."""
    steps = []
    scratch = World()
    for number, action in enumerate(actions, start=1):
        scratch.stamp.now = stamp(number, action.name)
        action.apply(scratch)

        def apply(number: int = number, action: Action = action) -> None:
            world.ticks.now = t(number)
            world.stamp.now = stamp(number, action.name)
            action.apply(world)

        steps.append(
            Step(
                action.name,
                apply,
                expect=dict.fromkeys(action.expect, "changed"),
                principals=dict(scratch.want),
                unknown=frozenset(scratch.unknown),
                denied=frozenset(scratch.denied),
                too_large=frozenset(scratch.too_large),
            )
        )

    def limit(on: SourceLimit | None) -> Callable[[], None]:
        return lambda: setattr(world.transport, "limit", on)

    switch = LimitSwitch(limit(SourceLimit()), limit(None))
    return Scenario(world.source(), steps, snapshot=snapshot, rate_limit=switch)


def missing_comments(given: Scenario, actions: tuple[Action, ...] = ACTIONS) -> list[str]:
    """``<step>:<comment>`` for every comment the site holds that a step states neither in
    ``principals`` nor in ``unknown``: the kit would read such a comment with no check."""
    scratch = World()
    found = []
    for action, step in zip(actions, given.steps, strict=True):
        action.apply(scratch)
        stated = set(step.principals) | step.unknown
        found += [f"{step.name}:{ident}" for ident in sorted(scratch.comments() - stated)]
    return found
