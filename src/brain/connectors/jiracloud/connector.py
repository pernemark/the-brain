"""The Jira Cloud connector class (M06-12) and its factory (M06-13).

Each contract method checks the source config first, then works through clients that live for that
call only, one request at a time. With ``api_base_url`` set, each call reads ``/serverInfo``
first. ``discover`` and ``changes`` trust their listing only when the same account answers
``/myself`` before and after it; ``fetch`` and ``permissions`` call an item gone only when an
account still answers. Nothing is kept between two calls but a refused sign-in, so a token that was
refused is not sent again by the instance, which the core builds anew for each job.

Log records hold fixed text, counts, reason codes and HTTP status codes only, never a key, name,
path, account or body. A rate limit of the source that ends a call leaves it as the contract's
``RateLimited`` (``docs/work/M06-10.md``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable
from datetime import UTC, datetime
from uuid import UUID

from brain.connectors.jiracloud import CONNECTOR_TYPE, access_reads, content, sync
from brain.connectors.jiracloud import changes as change_listing
from brain.connectors.jiracloud.access_reads import BUDGET
from brain.connectors.jiracloud.changes import REQUEST_BUDGET
from brain.connectors.jiracloud.checkpoint_policy import CheckpointRefused, first_pass, parse
from brain.connectors.jiracloud.client import (
    Client,
    Clock,
    Method,
    SignIn,
    Sleep,
    Unrequestable,
    Waits,
)
from brain.connectors.jiracloud.config import JiraCloudConfig, parse_config
from brain.connectors.jiracloud.errors import JiraCloudConfigError, JiraCloudError
from brain.connectors.jiracloud.listing import read_project, readable
from brain.connectors.jiracloud.principal_policy import NAMESPACE
from brain.connectors.jiracloud.session import check_site, signed_in, still_signed_in
from brain.core.connector_api import (
    ChangeBatch,
    Checkpoint,
    Connector,
    Discovery,
    FetchedItem,
    ItemGone,
    ItemRef,
    PermissionEvidence,
    PermissionSettingsRefused,
    PermissionUnknown,
    Source,
)

__all__ = ["CONNECTOR_TYPE", "JiraCloudConnector", "factory", "platform_clock"]

logger = logging.getLogger("brain.connectors.jiracloud")


class JiraCloudConnector:
    """Jira Cloud projects, issues and comments (spec M06, amendment of 2026-12-29)."""

    connector_type = CONNECTOR_TYPE
    principal_namespaces = frozenset({NAMESPACE})

    __slots__ = ("_clock", "_sign_ins", "_sleep")

    def __init__(self, clock: Clock, sleep: Sleep = asyncio.sleep) -> None:
        self._clock = clock
        self._sleep = sleep
        self._sign_ins: dict[UUID, SignIn] = {}

    def __repr__(self) -> str:
        return "<JiraCloudConnector>"

    def _client(
        self,
        source: Source,
        config: JiraCloudConfig,
        method: Method,
        waits: Waits,
        budget: int | None = None,
    ) -> Client:
        sign_in = self._sign_ins.setdefault(source.id, SignIn())
        return Client(source, config, method, waits, sign_in, budget)

    def _waits(self) -> Waits:
        """The waits of one contract call: made once in each, for all of its clients."""
        return Waits(self._clock, self._sleep)

    async def discover(self, source: Source) -> Discovery:
        config = parse_config(source.config)
        client = self._client(source, config, "discover", self._waits())
        try:
            await check_site(client, config)
            account = await signed_in(client)
            found, tally = await sync.discover(client, config)
            await still_signed_in(client, account)
        except Unrequestable:
            raise JiraCloudError("unrequestable") from None
        logger.info(
            "jiracloud discover",
            extra={
                "fields": {
                    "items": len(found.items),
                    "skipped": tally.skipped,
                    "left_out": tally.left_out,
                    "comments_over_bound": tally.over_bound,
                    "projects_not_read": tally.not_read,
                }
            },
        )
        return found

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        config = parse_config(source.config)
        now: datetime = self._clock()
        refused = False
        try:
            state = first_pass(now) if checkpoint is None else parse(checkpoint.value)
        except CheckpointRefused:
            refused = True
        if refused:
            raise JiraCloudError("malformed")
        waits = self._waits()
        outer = self._client(source, config, "changes", waits)
        budgeted = self._client(source, config, "changes", waits, REQUEST_BUDGET)
        try:
            await check_site(outer, config)
            account = await signed_in(outer)
            projects = readable([await read_project(outer, key) for key in config.projects])
            batch, tally = await change_listing.changes(budgeted, config, projects, state, now)
            await still_signed_in(outer, account)
        except Unrequestable:
            raise JiraCloudError("unrequestable") from None
        logger.info(
            "jiracloud changes",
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
        client = self._client(source, config, "fetch", self._waits())
        limit = source.limits.max_item_bytes
        try:
            await check_site(client, config)
            return await _gone_if_signed_in(
                client, content.fetch(client, config, item_ref, self._clock, limit)
            )
        except Unrequestable:
            raise JiraCloudError("unrequestable") from None

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        config = _config_or_unknown(source)
        client = self._client(source, config, "permissions", self._waits(), BUDGET)
        failed = False
        try:
            await check_site(client, config)
            result = await _gone_if_signed_in(
                client,
                access_reads.permissions(
                    client, config, item_ref.external_id, item_ref.path, self._clock
                ),
            )
        except Unrequestable:
            failed = True
        if failed:
            raise PermissionUnknown("a Jira permission value is never requested")
        logger.info(
            "jiracloud permissions",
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


def platform_clock() -> datetime:
    return datetime.now(UTC)


def factory() -> Connector:
    """The connector with the platform's clock. No I/O, no configuration, no secret."""
    return JiraCloudConnector(platform_clock)


async def _gone_if_signed_in[T](client: Client, work: Awaitable[T]) -> T:
    """``await work``; an ``ItemGone`` of it stands only while an account answers ``/myself``."""
    try:
        return await work
    except ItemGone:
        await signed_in(client)
        raise


def _config_or_unknown(source: Source) -> JiraCloudConfig:
    setting: str | None = None
    try:
        return parse_config(source.config)
    except JiraCloudConfigError as error:
        setting = error.setting
    raise PermissionSettingsRefused("the Jira source config is not valid", setting)
