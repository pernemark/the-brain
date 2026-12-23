"""A synthetic site with every kind of read, and a transport that is rate limited at chosen
requests (M06-10 criteria 2 to 4 and 9)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from brain.connectors.jira.access_model import Grants, Holder, SecurityLevel
from brain.core.connector_api import CheckedConnector, ItemRef, Source
from brain.core.fetch_adapters import Hop
from brain.testing.fake_fetch import Exchange, Replayed, ReplayTransport

from .server import (
    NOW,
    FakeSite,
    Reads,
    comment,
    connector,
    grant,
    issue,
    limited,
    project,
    search,
    source,
)

LATER = NOW + timedelta(days=1)  # the injected reads are never the oldest read
PROJECT = ItemRef("project:10000", "ALPHA")
ISSUE = ItemRef("20000", "ALPHA/ALPHA-1")
COMMENT = ItemRef("comment:30000", "ALPHA/ALPHA-1/comment-30000")
Call = Callable[[CheckedConnector, Source], Awaitable[Any]]
CALLS: dict[str, Call] = {
    "discover": lambda c, s: c.discover(s),
    "changes": lambda c, s: c.changes(s, None),
    "fetch project": lambda c, s: c.fetch(s, PROJECT),
    "fetch issue": lambda c, s: c.fetch(s, ISSUE),
    "fetch comment": lambda c, s: c.fetch(s, COMMENT),
    "permissions project": lambda c, s: c.permissions(s, PROJECT),
    "permissions issue": lambda c, s: c.permissions(s, ISSUE),
    "permissions comment": lambda c, s: c.permissions(s, COMMENT),
}
PERMISSIONS = [name for name in CALLS if name.startswith("permissions")]


def every_read() -> tuple[FakeSite, Reads]:
    """Grants to groups, a role, a custom field and a username, a security level, and a comment
    restricted to a role; two issues and two comments, so a listing is not one request."""
    field_id = "customfield_10010"
    site = FakeSite(
        projects=[project("10000", "ALPHA")],
        issues=[
            issue(
                "20000", "ALPHA-1", "10000", security={"id": "10100"}, **{field_id: {"key": "u1"}}
            ),
            issue("20001", "ALPHA-2", "10000"),
        ],
        comments={
            "20000": [comment("30000", visibility={"type": "role", "value": "Developers"})],
            "20001": [comment("30001")],
        },
        grants={
            "10000": [
                grant({"type": "group", "parameter": "readers"}),
                grant({"type": "projectRole", "parameter": "10002"}),
                grant({"type": "userCustomField", "parameter": field_id}),
                grant({"type": "user", "user": {"name": "user-two"}}),
            ]
        },
        levels={"10000": ["10100"]},
        role_list=[{"id": 10002, "name": "Developers"}],
        roles={
            ("10000", "10002"): {
                "id": 10002,
                "name": "Developers",
                "actors": [{"type": "atlassian-group-role-actor", "name": "devs"}],
            }
        },
        groups={"readers": [{"key": "u1"}], "devs": [{"key": "u1"}], "team": [{"key": "u1"}]},
        users={"u1": {"key": "u1", "active": True}},
        names={"user-two": {"name": "user-two", "key": "u2", "active": True}},
    )
    site.extra += search("project in (10000) ORDER BY updated ASC, key ASC", site.issues)
    level = SecurityLevel("10100", Grants((Holder("group", "team"),), True, LATER))
    return site, Reads(levels={("10000", "10100"): level}, site_at=LATER)


class LimitedTransport(ReplayTransport):
    """Answers the request with each number in ``limits`` (from 0) with a 429 that has those
    headers, and every other one from ``exchanges``; ``at`` is the clock's time at each request."""

    def __init__(self, exchanges: list[Exchange], limits: dict[int, tuple[tuple[str, str], ...]]):
        super().__init__(exchanges)
        self.limits = limits
        self.clock: Clock | None = None
        self.at: list[datetime] = []

    async def send(self, hop: Hop) -> Replayed:
        found = self.limits.get(len(self.asked))
        if self.clock is not None:
            self.at.append(self.clock.now)
        served = self.exchanges
        if found is not None:
            self.exchanges = [limited(hop.url.text, *found), *served]
        try:
            return await super().send(hop)
        finally:
            self.exchanges = served


@dataclass
class Clock:
    """Moves a millisecond at each reading, and by each sleep, which it records."""

    now: datetime = NOW
    slept: list[float] = field(default_factory=list)

    def __call__(self) -> datetime:
        self.now += timedelta(milliseconds=1)
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += timedelta(seconds=seconds)


@dataclass
class Bench:
    """One connector over :func:`every_read`, limited at chosen requests."""

    limits: dict[int, tuple[tuple[str, str], ...]] = field(default_factory=dict)
    clock: Clock = field(default_factory=Clock)

    def __post_init__(self) -> None:
        site, reads = every_read()
        self.transport = LimitedTransport(site.exchanges(), self.limits)
        self.transport.clock = self.clock
        self.source = source(self.transport, "ALPHA")
        self.connector = connector(reads, self.clock, self.clock.sleep)

    async def run(self, name: str) -> Any:
        return await CALLS[name](self.connector, self.source)


def wait(value: object) -> tuple[tuple[str, str], ...]:
    return (("Retry-After", str(value)),)
