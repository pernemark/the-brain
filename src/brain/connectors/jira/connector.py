"""The Jira Data Center connector class and its factory (M06-6 decisions 2, 12 and 13).

A password that Jira refused is not sent again by this instance, which the core builds anew for
each job: one attempt of a job costs one failed sign-in (``docs/work/M06-17.md`` 4).

Each contract method checks the source config first, then works through one :class:`Client`
that lives for that call only. Log records hold fixed text, counts, reason codes and HTTP status
codes only, never a key, name, path or body. A value that is never requested (empty, ``.`` or
``..``) ends the call with the method's own error.

The factory :func:`factory` builds the connector with :data:`UNDOCUMENTED` reads and the platform
clock: an issue or comment with a security level stays invisible, and nothing is ``public``,
until the owner settles where level holders and the anonymous setting are read from.

A rate limit of the source that ends a call leaves it as the contract's ``RateLimited``: no method
catches it here, one raised by the injected reads included (``docs/work/M06-10.md``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from brain.connectors.jira import CONNECTOR_TYPE, access_reads, content, sync
from brain.connectors.jira import changes as change_listing
from brain.connectors.jira.access_model import SecurityLevel, Site
from brain.connectors.jira.access_reads import BUDGET, PermissionReads
from brain.connectors.jira.changes import REQUEST_BUDGET
from brain.connectors.jira.checkpoint_policy import CheckpointRefused, first_pass, parse
from brain.connectors.jira.client import Client, SignIn, Sleep, Unrequestable, Waits
from brain.connectors.jira.config import JiraConfig, parse_config
from brain.connectors.jira.errors import JiraConfigError, JiraError
from brain.connectors.jira.principal_policy import NAMESPACE
from brain.core.connector_api import (
    ChangeBatch,
    Checkpoint,
    Connector,
    Discovery,
    FetchedItem,
    ItemRef,
    PermissionEvidence,
    PermissionSettingsRefused,
    PermissionUnknown,
    Source,
)

logger = logging.getLogger("brain.connectors.jira")
Clock = Callable[[], datetime]

__all__ = [
    "CONNECTOR_TYPE",
    "UNDOCUMENTED",
    "JiraConnector",
    "Undocumented",
    "factory",
    "platform_clock",
]


def platform_clock() -> datetime:
    return datetime.now(UTC)


class Undocumented:
    """The factory's reads: neither has a documented resource (decision 2)."""

    __slots__ = ("_clock",)

    def __init__(self, clock: Clock) -> None:
        self._clock = clock

    def __repr__(self) -> str:
        return "<Undocumented>"

    async def level_grants(self, source: Source, project_id: str, level_id: str) -> SecurityLevel:
        raise PermissionUnknown("Jira security level holders have no documented source")

    async def site(self, source: Source) -> Site:
        return Site(None, self._clock())


UNDOCUMENTED = Undocumented(platform_clock)


class JiraConnector:
    """Jira Data Center projects, issues and comments (spec M06)."""

    connector_type = CONNECTOR_TYPE
    principal_namespaces = frozenset({NAMESPACE})

    __slots__ = ("_clock", "_reads", "_sign_ins", "_sleep")

    def __init__(self, reads: PermissionReads, clock: Clock, sleep: Sleep = asyncio.sleep) -> None:
        self._reads = reads
        self._clock = clock
        self._sleep = sleep
        self._sign_ins: dict[UUID, SignIn] = {}

    def __repr__(self) -> str:
        return "<JiraConnector>"

    def _sign_in(self, source: Source) -> SignIn:
        return self._sign_ins.setdefault(source.id, SignIn())

    def _waits(self) -> Waits:
        """The waits of one contract call: made once in each, for all of its clients."""
        return Waits(self._clock, self._sleep)

    async def discover(self, source: Source) -> Discovery:
        config = parse_config(source.config)
        try:
            client = Client(
                source, config, "discover", self._waits(), sign_in=self._sign_in(source)
            )
            found, tally = await sync.discover(client, config)
        except Unrequestable:
            raise JiraError("unrequestable") from None
        logger.info(
            "jira discover",
            extra={
                "fields": {
                    "items": len(found.items),
                    "skipped": tally.skipped,
                    "left_out": tally.left_out,
                    "comments_over_bound": tally.over_bound,
                }
            },
        )
        return found

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        config = parse_config(source.config)
        now = self._clock()
        refused = False
        try:
            state = first_pass(now) if checkpoint is None else parse(checkpoint.value)
        except CheckpointRefused:
            refused = True
        if refused:
            raise JiraError("malformed")
        waits = self._waits()
        sign_in = self._sign_in(source)
        projects = Client(source, config, "changes", waits, sign_in=sign_in)
        client = Client(source, config, "changes", waits, REQUEST_BUDGET, sign_in)
        try:
            batch, tally = await change_listing.changes(projects, client, config, state, now)
        except Unrequestable:
            raise JiraError("unrequestable") from None
        logger.info(
            "jira changes",
            extra={
                "fields": {
                    "changes": len(batch.changes),
                    "complete": batch.complete,
                    "left_out": tally.left_out,
                    "comments_over_bound": tally.over_bound,
                }
            },
        )
        return batch

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        config = parse_config(source.config)
        client = Client(source, config, "fetch", self._waits(), sign_in=self._sign_in(source))
        limit = source.limits.max_item_bytes
        try:
            return await content.fetch(client, config, item_ref, self._clock, limit)
        except Unrequestable:
            raise JiraError("unrequestable") from None

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        config = _config_or_unknown(source)
        client = Client(source, config, "permissions", self._waits(), BUDGET, self._sign_in(source))
        failed = False
        try:
            result = await access_reads.permissions(
                client,
                config,
                self._reads,
                source,
                item_ref.external_id,
                item_ref.path,
                self._clock,
            )
        except Unrequestable:
            failed = True
        if failed:
            raise PermissionUnknown("a Jira permission value is never requested")
        logger.info(
            "jira permissions",
            extra={
                "fields": {
                    "principals": len(result.evidence.principals),
                    "exact": result.exact,
                    "reasons": dict(result.reasons),
                    "requests": client.requests,
                }
            },
        )
        return result.evidence


def _config_or_unknown(source: Source) -> JiraConfig:
    setting: str | None = None
    try:
        return parse_config(source.config)
    except JiraConfigError as error:
        setting = error.setting
    raise PermissionSettingsRefused("the Jira source config is not valid", setting)


def factory() -> Connector:
    """The connector with the documented reads only. No I/O, no secret, no registration."""
    return JiraConnector(UNDOCUMENTED, platform_clock)
