"""What the tests put on the model: the live transport, the synthetic ``PermissionReads`` and the
small site of the scenarios (M06-7 decision 4). Synthetic."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime

from brain.connectors.jira.access_model import Grants, Holder, SecurityLevel, Site, UserRef
from brain.core.connector_api import Source
from brain.core.fetch_adapters import Hop
from brain.testing.fake_fetch import Exchange, Replayed, ReplayTransport

from .model import LEVEL, ROLE_NAME, Model, Space
from .server import limited, status

Hook = Callable[[str], Awaitable[None]]


@dataclass
class SourceLimit:
    """A rate limit of the whole source, met at the first URL that holds ``at`` and then by every
    later request (``late``); each is answered 429 with ``Retry-After: wait``."""

    at: str = ""
    wait: str = "3600"
    met: str | None = None
    late: list[str] = field(default_factory=list)

    def answer(self, url: str) -> Exchange | None:
        if self.met is not None:
            self.late.append(url)
        elif self.at in url:
            self.met = url
        return None if self.met is None else limited(url, ("Retry-After", self.wait))


@dataclass
class LiveTransport(ReplayTransport):
    """Serves ``model``'s present state. ``fail`` answers a URL holding the text with that status;
    ``hook`` is awaited with each URL before it is answered; ``limit`` comes before every answer."""

    model: Model = field(default_factory=Model)
    fail: dict[str, int] = field(default_factory=dict)
    hook: Hook | None = None
    limit: SourceLimit | None = None

    def __post_init__(self) -> None:
        self.exchanges = self.model.exchanges()  # the resolver learns its hosts from these

    async def send(self, hop: Hop) -> Replayed:
        url = hop.url.text
        if self.hook is not None:
            await self.hook(url)
        failing = [status(url, code) for text, code in self.fail.items() if text in url]
        limit = None if self.limit is None else self.limit.answer(url)
        if limit is not None:
            failing.insert(0, limit)
        self.exchanges = [*failing, *self.model.exchanges(url)]
        return await super().send(hop)


def live(model: Model) -> LiveTransport:
    return LiveTransport([], model=model)


@dataclass
class SiteReads:
    """A synthetic ``PermissionReads`` over the model's security level holders."""

    model: Model
    clock: Callable[[], datetime]

    async def level_grants(self, source: Source, project_id: str, level_id: str) -> SecurityLevel:
        holders = [Holder("group", name) for name in self.model.level_groups]
        holders += [
            Holder("user", None, UserRef("key", key, True)) for key in self.model.level_users
        ]
        return SecurityLevel(level_id, Grants(tuple(holders), True, self.clock()))

    async def site(self, source: Source) -> Site:
        return Site(None, self.clock())


def small_site(stamp: Callable[[], datetime] | None = None) -> Model:
    """ALPHA and BETA (configured) and GAMMA (not); ALPHA-4 has a security level; comment 30002
    is restricted to the group ``testers`` and 30003 to the role ``Developers``."""
    model = Model(
        members={"staff": ["u-bob", "u-cat"], "devs": ["u-ann"], "testers": ["u-ann", "u-cat"]},
        level_groups=["devs"],
        level_users=["u-dan"],
    )
    model.members.update(ops=["u-eve"], leads=["u-fay"])
    model.active = dict.fromkeys(("u-ann", "u-bob", "u-cat", "u-dan", "u-eve", "u-fay"), True)
    if stamp is not None:
        model.stamp = stamp
    model.projects = {
        "10000": Space("ALPHA", ["staff"], ["u-dan"], ["devs"]),
        "10001": Space("BETA", ["staff"], [], ["ops"]),
        "10002": Space("GAMMA", ["staff"], [], ["devs"]),
    }
    model.add("20001", "10000", "ALPHA-1", ("30001", "30002"), link="20003")
    model.add("20002", "10000", "ALPHA-2", parent="20001")
    model.add("20003", "10000", "ALPHA-3", ("30003",))
    model.add("20004", "10000", "ALPHA-4", ("30004",), level=LEVEL)
    for number in (5, 6, 7):
        model.add(f"2000{number}", "10000", f"ALPHA-{number}", (f"3000{number}",))
    model.add("20008", "10000", "ALPHA-8")
    model.add("20009", "10000", "ALPHA-9", ("30009",))
    model.add("21001", "10001", "BETA-1", ("31001",))
    model.add("21002", "10001", "BETA-2")
    model.issues["20001"].comments["30002"].visibility = ("group", "testers")
    model.issues["20003"].comments["30003"].visibility = ("role", ROLE_NAME)
    return model


ISSUES = (
    "20001",
    "20002",
    "20003",
    "20004",
    "20005",
    "20006",
    "20007",
    "20008",
    "20009",
    "21001",
    "21002",
)
COMMENTS = tuple(
    f"comment:{n}" for n in (30001, 30002, 30003, 30004, 30005, 30006, 30007, 30009, 31001)
)
PROJECTS = ("project:10000", "project:10001")
ALL_ITEMS = (*PROJECTS, *ISSUES, *COMMENTS)
