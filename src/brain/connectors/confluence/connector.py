"""The Confluence Data Center connector class and its factory (M06-2 decisions 2, 12 and 13).

Each contract method checks the source config first, then works through one :class:`Client`
that lives for that call only. Log records hold fixed text, counts, reason codes and HTTP status
codes only, never a title, key, name, id, URL, path, principal, token or content. A value that is
never requested (empty, ``.`` or ``..``) ends the call with the method's own error. A limit of the
source as a whole leaves every method as the contract's ``RateLimited`` (M06-9).

A password that Confluence refused is not sent again by this instance, which the core builds anew
for each job: one attempt of a job costs one failed sign-in (``docs/work/M06-18.md``).

The factory :func:`factory` builds the connector with the documented reads and the platform clock.
The groups that may view a space are read from Confluence 9.1 on (:mod:`space_reads`, M06-19); on
an older version every item stays invisible. The public Data Center REST reference documents no
source of user states (:data:`UNDOCUMENTED`), so no user principal is emitted (fail closed, D5).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

from brain.connectors.confluence import CONNECTOR_TYPE, access_reads, content, sync
from brain.connectors.confluence import changes as change_listing
from brain.connectors.confluence.access_model import UserState
from brain.connectors.confluence.access_policy import AccessResult
from brain.connectors.confluence.access_reads import BUDGET, PermissionReads
from brain.connectors.confluence.checkpoint_policy import CheckpointRefused, first_pass, parse
from brain.connectors.confluence.client import (
    Client,
    Clock,
    Method,
    SignIn,
    Sleep,
    Unrequestable,
)
from brain.connectors.confluence.config import ConfluenceConfig, parse_config
from brain.connectors.confluence.errors import ConfluenceConfigError, ConfluenceError
from brain.connectors.confluence.principal_policy import NAMESPACE
from brain.connectors.confluence.space_reads import DocumentedReads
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

__all__ = [
    "CONNECTOR_TYPE",
    "UNDOCUMENTED",
    "ConfluenceConnector",
    "Undocumented",
    "factory",
    "platform_clock",
]

logger = logging.getLogger("brain.connectors.confluence")


def platform_clock() -> datetime:
    return datetime.now(UTC)


class Undocumented:
    """The states of users have no documented resource (decision 2): no user has one."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "<Undocumented>"

    async def user_states(self, source: Source, user_keys: Sequence[str]) -> Sequence[UserState]:
        return ()


UNDOCUMENTED = Undocumented()


class ConfluenceConnector:
    """Confluence Data Center spaces: pages, blog posts and attachments (spec M06)."""

    connector_type = CONNECTOR_TYPE
    principal_namespaces = frozenset({NAMESPACE})

    __slots__ = ("_clock", "_reads", "_sign_ins", "_sleep")

    def __init__(self, reads: PermissionReads, clock: Clock, sleep: Sleep = asyncio.sleep) -> None:
        self._reads = reads
        self._clock = clock
        self._sleep = sleep
        self._sign_ins: dict[UUID, SignIn] = {}

    def __repr__(self) -> str:
        return "<ConfluenceConnector>"

    def _client(
        self, source: Source, config: ConfluenceConfig, method: Method, budget: int | None = None
    ) -> Client:
        sign_in = self._sign_ins.setdefault(source.id, SignIn())
        return Client(
            source, config, method, budget, clock=self._clock, sleep=self._sleep, sign_in=sign_in
        )

    async def discover(self, source: Source) -> Discovery:
        config = parse_config(source.config)
        failed = False
        try:
            found, tally = await sync.discover(self._client(source, config, "discover"), config)
        except Unrequestable:
            failed = True
        if failed:
            raise ConfluenceError("unrequestable")
        fields = {"items": len(found.items), "skipped": tally.skipped, "left_out": tally.left_out}
        logger.info("confluence discover", extra={"fields": fields})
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
            raise ConfluenceError("malformed")
        client = self._client(source, config, "changes")
        failed = False
        try:
            batch, tally = await change_listing.changes(client, config, state, now)
        except Unrequestable:
            failed = True
        if failed:
            raise ConfluenceError("unrequestable")
        fields = {
            "changes": len(batch.changes),
            "complete": batch.complete,
            "skipped": tally.skipped,
            "left_out": tally.left_out,
        }
        logger.info("confluence changes", extra={"fields": fields})
        return batch

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        config = parse_config(source.config)
        client = self._client(source, config, "fetch")
        limit = source.limits.max_item_bytes
        failed = False
        try:
            return await content.fetch(client, config, item_ref, self._clock, limit)
        except Unrequestable:
            failed = True
        except ConfluenceError as error:
            if error.reason == "attachment_type":  # the run records the class only
                fields = {"reason": error.reason}
                logger.info("confluence download refused", extra={"fields": fields})
            raise
        assert failed
        raise ConfluenceError("unrequestable")

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        client: Client | None = None
        failure: Exception | None = None
        result: AccessResult | None = None
        try:
            config = _config_or_unknown(source)
            client = self._client(source, config, "permissions", BUDGET)
            result = await access_reads.permissions(
                client, config, self._reads, source, item_ref.external_id, self._clock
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
            "confluence permissions",
            extra={"fields": fields},
        )
        return result.evidence


def _config_or_unknown(source: Source) -> ConfluenceConfig:
    setting: str | None = None
    try:
        return parse_config(source.config)
    except ConfluenceConfigError as error:
        setting = error.setting
    raise PermissionSettingsRefused("the Confluence source config is not valid", setting)


def factory() -> Connector:
    """The connector with the documented reads only. No I/O, no secret, no registration."""
    return ConfluenceConnector(DocumentedReads(UNDOCUMENTED), platform_clock)
