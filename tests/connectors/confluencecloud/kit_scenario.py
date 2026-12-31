"""The contract-kit scenario of M06-16 on the synthetic site. Synthetic: hand-written answers in
the shapes of the vendor's documented Confluence Cloud REST API, versions 1 and 2, as read for
M06-14 and M06-15 (2026-12-29); no real site was used.

The stamp rule: with ``t_j = T0 + 72h * j`` the injected clock of step ``j``, a step stamps what
it changes ``t_(j-1) - 48h``. A checkpoint's ``since`` is the start of the pass before its own
less 36 hours, so the pass of step ``j`` asks for ``lastmodified >= t_(j-2) - 36h``: a change is
read by its own pass and never again. The one exception is that the passes of steps 2 and 3 ask
for the same instant, so step 2 makes no version.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from brain.core.connector_api import MAX_TITLE_BYTES, Source
from brain.testing.connector_contract import Scenario, Step
from brain.testing.connector_contract_limit import LimitSwitch

from .server import NOW, Cloud, Model, group, small_model, source, user

LIMIT = 2 * MAX_TITLE_BYTES  # max_item_bytes of the scenario's source
HOUR = timedelta(hours=1)
_SINCE = re.compile(r'lastmodified >= "([0-9 :-]{16})"')

STAFF, ANN, CAT = group("staff"), user("u-ann"), user("u-cat")
EVERYONE = frozenset({STAFF, ANN})
NO_ANN = frozenset({STAFF})  # u-ann deactivated
INITIAL = ("10", "11", "12", "13", "blog20", "att30")
UNDER_TEN = ("10", "11", "att30")
RULE_18 = ("14", "15", "16")


def t(step: int) -> datetime:
    return NOW + 72 * step * HOUR


@dataclass
class Ticks:
    now: datetime = NOW

    def __call__(self) -> datetime:
        return self.now


class Dated(Cloud):
    """The site with a ``lastmodified`` of every item, which its content search honours."""

    def __init__(self, model: Model) -> None:
        super().__init__(model)
        self.page_size = 100  # the search below filters the whole of an unfiltered answer
        self.stamps: dict[str, datetime] = {}

    def _v1(self, names: list[str], query: dict[str, str]) -> Any:
        found = _SINCE.search(query.get("cql", ""))
        if names != ["content", "search"] or found is None:
            return super()._v1(names, query)
        since = datetime.strptime(found[1], "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
        everything = super()._v1(names, {**query, "cursor": "c=0"})
        matched = [r for r in everything["results"] if self.stamps[r["id"]] >= since]
        return self._list(matched, query)


class World:
    """The site, the clock and the running expected evidence of the scenario."""

    def __init__(self) -> None:
        self.ticks = Ticks()
        self.stamped = t(0)
        self.want: dict[str, frozenset[str]] = {}
        self.unknown: set[str] = set()
        self.denied: set[str] = set()
        self.too_large: set[str] = set()
        self.model = small_model()
        self.model.add("12", "page", "Second")
        self.model.add("13", "page", "Third")
        self.site = Dated(self.model)
        for ident in (*self.model.nodes, *self.model.attachments):
            self.touch(ident)

    def source(self) -> Source:
        return source(self.site, limit=LIMIT)

    def touch(self, ident: str) -> None:
        self.site.stamps[ident] = self.stamped - 48 * HOUR

    def edit(self, ident: str) -> None:
        if ident in self.model.nodes:
            self.model.nodes[ident].version += 1
            self.model.nodes[ident].body += "<p>edited</p>"
        else:
            self.model.attachments[ident].version += 1
            self.model.attachments[ident].data += b" edited"
        self.touch(ident)

    def add(self, ident: str, title: str) -> None:
        self.model.add(ident, "page", title)
        self.touch(ident)

    def restrict(self, ident: str, *readers: str) -> None:
        node = self.model.nodes[ident]
        node.state = "VIEW_RESTRICTED" if readers else "OPEN"
        node.readers = [("group", name) for name in readers]

    def live(self) -> set[str]:
        """The external ids of the items the site has now."""
        found = {
            f"blog{i}" if n.type == "blogpost" else i
            for i, n in self.model.nodes.items()
            if n.status == "current" and n.type != "folder"
        }
        return found | set(self.model.attachments)


@dataclass(frozen=True)
class Action:
    name: str
    apply: Callable[[World], None]
    expect: tuple[str, ...] = ()


def _initial(w: World) -> None:
    w.want.update(dict.fromkeys(INITIAL, EVERYONE))


def _restrict(ident: str, *readers: str) -> Callable[[World], None]:
    def apply(w: World) -> None:
        w.restrict(ident, *readers)
        w.want.update(dict.fromkeys(UNDER_TEN, frozenset({CAT}) if readers else EVERYONE))

    return apply


def _edit(w: World) -> None:
    w.edit("10")
    w.edit("att30")


def _deactivate(w: World) -> None:
    w.model.users["u-ann"]["status"] = "inactive"
    w.want.update(dict.fromkeys(w.want, NO_ANN))


def _roles(w: World) -> None:
    w.model.mode = "ROLES"


def _transition(w: World) -> None:
    w.model.mode = "ROLES_TRANSITION"
    w.unknown.update(w.want)
    w.want.clear()


def _denied(w: World) -> None:
    w.model.mode = "ROLES"
    w.want.update(dict.fromkeys(w.unknown - {"13"}, NO_ANN))
    w.unknown.clear()
    w.edit("13")
    w.site.fail["/pages/13"] = 403
    w.denied.add("13")
    w.unknown.add("13")


def _too_large(w: World) -> None:
    w.site.fail.clear()
    w.denied.clear()
    w.unknown.clear()
    w.want["13"] = NO_ANN
    w.model.attach("att31", "12", "large.bin", data=b"x" * (LIMIT + 1))
    w.touch("att31")
    w.too_large.add("att31")
    w.want["att31"] = NO_ANN


def _rule_18(w: World) -> None:
    titles = ("nul\x00title", "lone \ud800 surrogate", "x" * (MAX_TITLE_BYTES + 100))
    for ident, title in zip(RULE_18, titles, strict=True):
        w.add(ident, title)
        w.want[ident] = NO_ANN


def _gone(w: World) -> None:
    w.model.nodes["13"].status = "trashed"
    w.touch("13")
    del w.want["13"]


ACTIONS = (
    Action("initial", _initial, INITIAL),
    Action("restrict-page", _restrict("10", "leads")),
    Action("open-page", _restrict("10")),
    Action("restrict-folder", _restrict("5", "leads")),
    Action("open-folder", _restrict("5")),
    Action("edit", _edit, ("10", "att30")),
    Action("deactivate", _deactivate),
    Action("roles", _roles),
    Action("transition", _transition),
    Action("denied", _denied, ("13",)),
    Action("too-large", _too_large, ("att31",)),
    Action("rule-18", _rule_18, RULE_18),
    Action("gone", _gone),
)


def scenario(world: World) -> Scenario:
    """The steps of :data:`ACTIONS`. A step's expectations are fixed values taken after its action,
    so each action runs on a scratch world first and then on the real one. The limit answers every
    request with 429 and a wait that the connector does not sleep (M06-9)."""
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
        return lambda: setattr(world.site, "limit", (lambda _: answer) if on else None)

    switch = LimitSwitch(throttle(True), throttle(False))
    return Scenario(world.source(), steps, snapshot=True, rate_limit=switch)


def unstated_items(given: Scenario) -> list[str]:
    """``<step>:<id>`` for every item the site holds that a step states neither in
    ``principals`` nor in ``unknown``: the kit would read it with no check."""
    scratch = World()
    found = []
    for number, (action, step) in enumerate(zip(ACTIONS, given.steps, strict=True), start=1):
        scratch.stamped = t(number - 1)
        action.apply(scratch)
        stated = set(step.principals) | step.unknown
        found += [f"{step.name}:{ident}" for ident in sorted(scratch.live() - stated)]
    return found
