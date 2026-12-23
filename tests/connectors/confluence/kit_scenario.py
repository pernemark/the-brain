"""The contract-kit scenario of M06-3 decision 3, on the stateful site. Synthetic.

The stamp rule: with ``t_j = T0 + 72h * j`` the injected clock of step ``j``, step 1 stamps its
changes ``t_1 - 48h`` and a step ``k >= 3`` that makes a version stamps ``t_(k-1) - 48h``, inside
``[t_(k-2) - 36h, t_(k-1) - 36h)``: read by its own pass and never again. Step 2 makes no
version. The kit's steps are 72 hours apart; the mutation that stamps ``t_2 - 48h`` in step 2
relies on steps at least 12 hours apart, so that the stamp falls inside pass 2's window.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from brain.connectors.confluence.connector import ConfluenceConnector
from brain.core.connector_api import MAX_TITLE_BYTES, Source
from brain.testing.connector_contract import Scenario, Step
from brain.testing.connector_contract_limit import LimitSwitch

from .model import LiveTransport, Model, SiteReads, live, never_sleep, small_site
from .server import group, source, user

T0 = datetime(2026, 1, 1, tzinfo=UTC)
LIMIT = 2_000  # max_item_bytes of the scenario's source
HOUR = timedelta(hours=1)


def t(step: int) -> datetime:
    return T0 + 72 * step * HOUR


def stamp_of(step: int) -> datetime:
    """The ``lastmodified`` of step ``step``'s versioned changes (1-based)."""
    return t(max(step - 1, 1)) - 48 * HOUR


@dataclass
class Ticks:
    now: datetime = T0

    def __call__(self) -> datetime:
        return self.now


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
        self.model.add("1007", "ALPHA")
        self.model.add("1008", "ALPHA")
        self.model.add("1102", "BETA", kind="blogpost")
        self.model.add("1103", "BETA")
        self.reads = SiteReads(self.ticks)
        self.transport: LiveTransport = live(self.model)

    def make_connector(self) -> ConfluenceConnector:
        return ConfluenceConnector(self.reads, self.ticks, never_sleep)

    def limit(self, on: bool) -> None:
        """Every request answers 429, with a wait the connector does not sleep (M06-9)."""
        self.transport.limit = (lambda url: (("Retry-After", "3600"),)) if on else None

    def source(self) -> Source:
        return source(self.transport, *self.model.configured, limit=LIMIT)


def everyone(devs: str = "devs") -> frozenset[str]:
    """The evidence of an unrestricted item: every group granted on the space, and ``u-dan``."""
    return frozenset({group("staff"), group(devs), group("leads"), user("u-dan")})


def users(*keys: str) -> frozenset[str]:
    return frozenset(user(k) for k in keys)


ITEMS = (
    "1001",
    "1002",
    "1003",
    "1004",
    "1005",
    "1006",
    "1007",
    "1008",
    "1101",
    "1102",
    "1103",
    "att2001",
    "att2002",
    "att2101",
)
UNDER_M = ("1002", "1003", "att2001")  # 1002 and its descendants
BETA = ("1101", "1102", "1103", "att2101", "1006")


@dataclass(frozen=True)
class Action:
    name: str
    apply: Callable[[World], None]
    expect: tuple[str, ...] = ()


def _initial(w: World) -> None:
    w.want.update(dict.fromkeys(ITEMS, everyone()))


def _restrict_group(w: World) -> None:
    w.model.restrict("1002", groups=["devs"])
    w.want.update(dict.fromkeys(UNDER_M, frozenset({group("devs")})))


def _restrict_users(w: World) -> None:
    w.model.restrict("1002", users=["u-dan", "u-cat", "u-eve"], groups=["devs"])
    kept = frozenset({group("devs")}) | users("u-dan", "u-cat", "u-eve")
    w.want.update(dict.fromkeys(UNDER_M, kept))
    # A listing that pages: its first page names one group and links to more (Security note 1).
    w.model.restrict("1007", groups=["devs"], _links={"next": "https://elsewhere.example.test/2"})
    w.want["1007"] = frozenset({group("devs")})


def _revoke_group(w: World) -> None:
    w.model.restrict("1002", users=["u-dan", "u-cat", "u-eve"])
    w.want.update(dict.fromkeys(UNDER_M, users("u-dan", "u-cat", "u-eve")))


def _edit(w: World) -> None:
    w.model.edit("1003")
    w.model.edit("att2001")


def _deactivate(w: World) -> None:
    w.reads.active["u-cat"] = False
    w.want.update(dict.fromkeys(UNDER_M, users("u-dan", "u-eve")))


def _rename(w: World) -> None:
    w.model.rename_group("devs", "builders")
    for key in w.model.spaces:
        w.reads.groups[key] = ["staff", "builders", "leads"]
    plain = [i for i in w.want if w.want[i] == everyone()]
    w.want.update(dict.fromkeys(plain, everyone("builders")))
    w.want["1007"] = frozenset({group("builders")})


def _move(w: World) -> None:
    w.model.move("1005", parent="1002")  # no version: not reported, narrower evidence
    w.model.move("1006", space="BETA")
    w.model.edit("1006")
    w.want["1005"] = users("u-dan", "u-eve")


def _unknown(w: World) -> None:
    w.reads.broken.add("BETA")
    w.unknown.update(BETA)
    for ident in BETA:
        w.want.pop(ident)
    w.model.cut.add("staff")  # u-eve's only way to the space grants
    w.want.update(dict.fromkeys((*UNDER_M, "1005"), users("u-dan")))


def _denied(w: World) -> None:
    w.reads.broken.clear()
    w.unknown.clear()
    w.model.cut.clear()
    w.want.update(dict.fromkeys(BETA, everyone("builders")))
    w.want.update(dict.fromkeys((*UNDER_M, "1005"), users("u-dan", "u-eve")))
    w.model.nodes["1103"].denied = True
    w.denied.add("1103")
    del w.want["1103"]


def _too_large(w: World) -> None:
    w.model.attach("att2003", "1001", size=LIMIT + 1)
    w.too_large.add("att2003")
    w.want["att2003"] = everyone("builders")


def _rule_18(w: World) -> None:
    titles = ("nul\x00title", "lone \ud800 surrogate", "x" * (MAX_TITLE_BYTES + 100))
    for ident, title in zip(("1201", "1202", "1203"), titles, strict=True):
        w.model.add(ident, "ALPHA", title=title)
        w.want[ident] = everyone("builders")


def _trash(w: World) -> None:
    w.model.trash("1008")
    del w.want["1008"]


INITIAL = Action("initial", _initial, tuple(ITEMS))
EDIT = Action("edit", _edit, ("1003", "att2001"))
ACTIONS = (
    INITIAL,
    Action("restrict-group", _restrict_group),
    Action("restrict-users", _restrict_users),
    Action("revoke-group", _revoke_group),
    EDIT,
    Action("deactivate", _deactivate),
    Action("rename", _rename),
    Action("move", _move, ("1006",)),
    Action("unknown", _unknown),
    Action("denied", _denied),
    Action("too-large", _too_large, ("att2003",)),
    Action("rule-18", _rule_18, ("1201", "1202", "1203")),
    Action("final", _trash),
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
    action on a scratch world first and then again on the real one."""
    steps = []
    scratch = World()
    for number, action in enumerate(actions, start=1):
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
    switch = LimitSwitch(lambda: world.limit(True), lambda: world.limit(False))
    return Scenario(world.source(), steps, snapshot=snapshot, rate_limit=switch)
