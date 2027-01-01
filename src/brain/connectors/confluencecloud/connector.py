"""The Confluence Cloud connector class (M06-15) and its factory (M06-16).

Each contract method checks the source config first, then works through one :class:`Client` that
lives for that call only, one request at a time. ``discover`` and ``changes`` ask who is signed in
before their first and after their last request; ``fetch`` and ``permissions``
ask before an ``ItemGone`` stands. Log records hold fixed text, counts, reason codes
and HTTP status codes only, never a title, key, name, id, URL, path, account, principal, token or
content.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from brain.connectors.confluencecloud import CONNECTOR_TYPE, access_reads, content, sync
from brain.connectors.confluencecloud import changes as change_listing
from brain.connectors.confluencecloud.access_policy import AccessResult
from brain.connectors.confluencecloud.checkpoint_policy import (
    CheckpointRefused,
    first_pass,
    parse,
)
from brain.connectors.confluencecloud.client import Client, Clock, Method, Sleep, Unrequestable
from brain.connectors.confluencecloud.config import CloudConfig, parse_config
from brain.connectors.confluencecloud.errors import ConfluenceCloudConfigError, ConfluenceCloudError
from brain.connectors.confluencecloud.principal_policy import NAMESPACE
from brain.connectors.confluencecloud.site import signed_in
from brain.core.connector_api import (
    ChangeBatch,
    Checkpoint,
    Connector,
    Discovery,
    FetchedItem,
    ItemDenied,
    ItemGone,
    ItemRef,
    PermissionEvidence,
    PermissionSettingsRefused,
    PermissionUnknown,
    RateLimited,
    Source,
)

__all__ = ["CONNECTOR_TYPE", "ConfluenceCloudConnector", "factory", "platform_clock"]

logger = logging.getLogger("brain.connectors.confluencecloud")


class ConfluenceCloudConnector:
    """Confluence Cloud spaces: pages, blog posts and attachments (spec M06)."""

    connector_type = NAMESPACE
    principal_namespaces = frozenset({NAMESPACE})

    __slots__ = ("_clock", "_sleep")

    def __init__(self, clock: Clock, sleep: Sleep = asyncio.sleep) -> None:
        self._clock = clock
        self._sleep = sleep

    def __repr__(self) -> str:
        return "<ConfluenceCloudConnector>"

    def _client(
        self, source: Source, config: CloudConfig, method: Method, budget: int | None = None
    ) -> Client:
        return Client(source, config, method, budget, clock=self._clock, sleep=self._sleep)

    async def _signed_in_throughout[T](
        self, client: Client, listing: Callable[[], Awaitable[T]]
    ) -> T:
        """``listing`` of one account that stayed signed in: else a listing made while the token
        had expired would delete what it did not see."""
        failed = False
        try:
            account = await signed_in(client)
            result = await listing()
            if await signed_in(client) != account:
                raise client.fail("account")
        except Unrequestable:
            failed = True
        if failed:
            raise ConfluenceCloudError("unrequestable")
        return result

    async def discover(self, source: Source) -> Discovery:
        config = parse_config(source.config)
        client = self._client(source, config, "discover")
        found, tally = await self._signed_in_throughout(
            client, lambda: sync.discover(client, config)
        )
        fields = {"items": len(found.items), "skipped": tally.skipped, "left_out": tally.left_out}
        logger.info("confluencecloud discover", extra={"fields": fields})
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
            raise ConfluenceCloudError("malformed")
        client = self._client(source, config, "changes")
        batch, tally = await self._signed_in_throughout(
            client, lambda: change_listing.changes(client, config, state, now)
        )
        fields = {
            "changes": len(batch.changes),
            "complete": batch.complete,
            "skipped": tally.skipped,
            "left_out": tally.left_out,
        }
        logger.info("confluencecloud changes", extra={"fields": fields})
        return batch

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        config = parse_config(source.config)
        client = self._client(source, config, "fetch")
        failed = False
        try:
            limit = source.limits.max_item_bytes
            return await _gone_if_signed_in(
                client, content.fetch(client, config, item_ref, self._clock, limit)
            )
        except Unrequestable:
            failed = True
        assert failed
        raise ConfluenceCloudError("unrequestable")

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        client: Client | None = None
        failure: Exception | None = None
        result: AccessResult | None = None
        try:
            config = _config_or_unknown(source)
            client = self._client(source, config, "permissions", access_reads.BUDGET)
            result = await _gone_if_signed_in(
                client,
                access_reads.permissions(client, config, item_ref.external_id, self._clock),
            )
        except PermissionSettingsRefused:
            raise  # of the settings alone, before any request: it keeps the setting's name
        except (ItemGone, ItemDenied, PermissionUnknown) as error:
            failure = type(error)(*error.args)
        except RateLimited:
            raise  # a limit of the source says nothing about the item (M06-9)
        except Exception:
            failure = PermissionUnknown("a Confluence permission value could not be read")
        if failure is not None:
            raise failure
        assert result is not None
        assert client is not None
        fields = {
            "principals": len(result.evidence.principals),
            "exact": result.exact,
            "reasons": dict(result.reasons),
            "requests": client.requests,
        }
        logger.log(
            logging.DEBUG if result.exact else logging.INFO,
            "confluencecloud permissions",
            extra={"fields": fields},
        )
        return result.evidence


async def _gone_if_signed_in[T](client: Client, work: Awaitable[T]) -> T:
    """``await work``; an ``ItemGone`` of it stands only while an account answers the read of the
    current user: an expired token can give a 404 (``docs/work/M06-23.md`` decision 4)."""
    try:
        return await work
    except ItemGone:
        await signed_in(client)
        raise


def _config_or_unknown(source: Source) -> CloudConfig:
    setting: str | None = None
    try:
        return parse_config(source.config)
    except ConfluenceCloudConfigError as error:
        setting = error.setting
    raise PermissionSettingsRefused("the Confluence Cloud source config is not valid", setting)


def platform_clock() -> datetime:
    return datetime.now(UTC)


def factory() -> Connector:
    """The connector with the platform's clock. No I/O, no configuration, no secret."""
    return ConfluenceCloudConnector(platform_clock)
