"""The contract-kit scenario of M06-13 on the stateful site. Synthetic: hand-written answers in the
shapes of the vendor's documented "Jira Cloud platform REST API" (version 2), as read for M06-11
and M06-12 (2026-12-29); no real site was used.

The stamp rule: with ``t_j = T0 + 72h * j`` the injected clock of step ``j``, a step stamps what
it changes ``t_(j-1) - 48h``. A checkpoint's ``pass_start`` is the time the pass before it ended,
so the pass of step ``j`` asks for ``updated >= t_(j-2) - 36h``: a change is read by its own pass
and never again. The one exception is that the passes of steps 2 and 3 ask for the same instant,
so those two steps change no issue. Every step that moves an issue's ``updated`` also edits each
comment of the issue.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from brain.core.connector_api import MAX_TITLE_BYTES, Source
from brain.testing.connector_contract import Scenario, Step
from brain.testing.connector_contract_limit import LimitSwitch

from .site import NOW, CloudTransport, Comment, G, Issue, U, config, small_site, source, transport

LIMIT = 2 * MAX_TITLE_BYTES  # max_item_bytes of the scenario's source
HOUR = timedelta(hours=1)


def t(step: int) -> datetime:
    return NOW + 72 * step * HOUR


@dataclass
class Ticks:
    now: datetime = NOW

    def __call__(self) -> datetime:
        return self.now


STAFF, DEVS, DAN = G("g-staff"), G("g-devs"), U("100000:dan")
ALPHA = frozenset({STAFF, DEVS, DAN})
BETA = frozenset({STAFF})
SECURED = frozenset({DEVS, DAN})
TESTERS = frozenset({U("100000:ann"), U("100000:cat")})  # comment 30002
ROLE_ONLY = frozenset({DEVS})  # comment 30003
ROLE = "10100"

INITIAL = (
    "20001", "20002", "20003", "20004", "20005", "21001",
    "comment:30001", "comment:30002", "comment:30003", "comment:30004", "comment:30005",
)  # fmt: skip
RULE_18 = ("20011", "20012", "20013")
IN_BETA = ("project:10001", "21001", "20005", "comment:30005")


class World:
    """The site, the clock and the running expected evidence of the scenario."""

    def __init__(self) -> None:
        self.ticks = Ticks()
        self.stamped = t(0)
        self.want: dict[str, frozenset[str]] = {}
        self.unknown: set[str] = set()
        self.denied: set[str] = set()
        self.too_large: set[str] = set()
        self.site = small_site()
        self.site.dated = True
        self.site.groups["g-leads"] = ["100000:bob"]
        self.add("20005", "ALPHA-5", comments={"30005": Comment()})
        for iid in self.site.issues:
            self.touch(iid)
        self.wire: CloudTransport = transport(self.site)

    def source(self) -> Source:
        return source(self.wire, config("ALPHA", "BETA"), limit=LIMIT)

    def touch(self, iid: str) -> None:
        stamp = (self.stamped - 48 * HOUR).strftime("%Y-%m-%dT%H:%M:%S.000+0000")
        issue = self.site.issues[iid]
        issue.updated = stamp
        for comment in issue.comments.values():
            comment.updated = stamp

    def add(self, iid: str, key: str, **more: object) -> None:
        self.site.issues[iid] = Issue(key, "10000", **more)  # type: ignore[arg-type]
        self.touch(iid)

    def comments(self) -> set[str]:
        return {f"comment:{n}" for issue in self.site.issues.values() for n in issue.comments}


@dataclass(frozen=True)
class Action:
    name: str
    apply: Callable[[World], None]
    expect: tuple[str, ...] = ()


def _initial(w: World) -> None:
    w.want.update(dict.fromkeys(INITIAL, ALPHA))
    w.want.update(dict.fromkeys(("project:10000",), ALPHA))
    w.want.update(dict.fromkeys(("project:10001", "21001"), BETA))
    w.want.update(dict.fromkeys(("20004", "comment:30004"), SECURED))
    w.want["comment:30002"] = TESTERS
    w.want["comment:30003"] = ROLE_ONLY


def _role_group(w: World) -> None:
    actor = {"type": "atlassian-group-role-actor", "actorGroup": {"groupId": "g-leads"}}
    w.site.projects["10000"].roles[ROLE].append(actor)
    changed = [k for k, v in w.want.items() if v == ALPHA]
    w.want.update(dict.fromkeys(changed, ALPHA | {G("g-leads")}))
    w.want["comment:30003"] = ROLE_ONLY | {G("g-leads")}


def _role_revoke(w: World) -> None:
    w.site.projects["10000"].roles[ROLE].pop()
    changed = [k for k, v in w.want.items() if v == ALPHA | {G("g-leads")}]
    w.want.update(dict.fromkeys(changed, ALPHA))
    w.want["comment:30003"] = ROLE_ONLY


def _edit(w: World) -> None:
    w.site.issues["20001"].description += " edited"
    w.touch("20001")


def _level(level: str | None, readers: frozenset[str]) -> Callable[[World], None]:
    def apply(w: World) -> None:
        w.site.issues["20005"].level = level
        w.touch("20005")
        w.want.update(dict.fromkeys(("20005", "comment:30005"), readers))

    return apply


def _comment_restricted(w: World) -> None:
    w.site.issues["20001"].comments["30001"].visibility = {
        "type": "group",
        "identifier": "g-testers",
        "value": "n",
    }
    w.touch("20001")
    w.want["comment:30001"] = TESTERS


def _move(w: World) -> None:
    issue = w.site.issues["20005"]
    issue.pid, issue.key = "10001", "BETA-5"
    w.touch("20005")
    w.want.update(dict.fromkeys(("20005", "comment:30005"), BETA))


def _deactivate(w: World) -> None:
    w.site.accounts["100000:dan"] = (False, "atlassian")
    w.want.update({k: v - {DAN} for k, v in w.want.items()})


def _unknown(w: World) -> None:
    w.site.override["/project/10001/permissionscheme"] = (403, {})
    w.unknown.update(IN_BETA)
    for ident in IN_BETA:
        w.want.pop(ident)


def _denied(w: World) -> None:
    w.site.override.clear()
    w.unknown.clear()
    w.want.update(dict.fromkeys(IN_BETA, BETA))
    w.site.override["/issue/20002?"] = (403, {})
    w.denied.add("20002")
    w.unknown.add("20002")
    del w.want["20002"]


def _too_large(w: World) -> None:
    w.site.override.clear()
    w.denied.clear()
    w.unknown.clear()
    w.want["20002"] = ALPHA - {DAN}
    w.add("20010", "ALPHA-10", description="x" * (LIMIT + 1))
    w.too_large.add("20010")
    w.want["20010"] = w.want["20002"]


def _rule_18(w: World) -> None:
    summaries = ("nul\x00summary", "lone \ud800 surrogate", "x" * (MAX_TITLE_BYTES + 100))
    for number, (iid, summary) in enumerate(zip(RULE_18, summaries, strict=True), start=11):
        w.add(iid, f"ALPHA-{number}", summary=summary)
        w.want[iid] = w.want["20002"]


def _gone(w: World) -> None:
    del w.site.issues["20003"], w.want["20003"], w.want["comment:30003"]


ACTIONS = (
    Action("initial", _initial, INITIAL),
    Action("role-group", _role_group),
    Action("role-revoke", _role_revoke),
    Action("edit", _edit, ("20001", "comment:30001", "comment:30002")),
    Action("level-set", _level("11000", SECURED), ("20005", "comment:30005")),
    Action("level-cleared", _level(None, ALPHA), ("20005", "comment:30005")),
    Action("comment-restricted", _comment_restricted, ("20001", "comment:30001")),
    Action("move", _move, ("20005", "comment:30005")),
    Action("deactivate", _deactivate),
    Action("unknown", _unknown),
    Action("denied", _denied),
    Action("too-large", _too_large, ("20010",)),
    Action("rule-18", _rule_18, RULE_18),
    Action("gone", _gone),
)


def scenario(world: World, *, limited: bool = True) -> Scenario:
    """The steps of :data:`ACTIONS`. A step's expectations are fixed values taken after its action,
    so each action runs on a scratch world first and then on the real one. The limit answers every
    request with 429 and a wait that the connector does not sleep (M06-10)."""
    steps = []
    scratch = World()
    for number, action in enumerate(ACTIONS, start=1):
        scratch.stamped = t(number - 1)
        action.apply(scratch)

        def apply(number: int = number, action: Action = action) -> None:
            world.ticks.now, world.stamped = t(number), t(number - 1)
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

    def throttle(on: bool) -> Callable[[], None]:
        answer = (("Retry-After", "3600"),)
        return lambda: setattr(world.site, "throttle", (lambda _: answer) if on else None)

    switch = LimitSwitch(throttle(True), throttle(False)) if limited else None
    return Scenario(world.source(), steps, snapshot=True, rate_limit=switch)


def missing_comments(given: Scenario) -> list[str]:
    """``<step>:<comment>`` for every comment the site holds that a step states neither in
    ``principals`` nor in ``unknown``: the kit would read such a comment with no check."""
    scratch = World()
    found = []
    for number, (action, step) in enumerate(zip(ACTIONS, given.steps, strict=True), start=1):
        scratch.stamped = t(number - 1)
        action.apply(scratch)
        stated = set(step.principals) | step.unknown
        found += [f"{step.name}:{ident}" for ident in sorted(scratch.comments() - stated)]
    return found
