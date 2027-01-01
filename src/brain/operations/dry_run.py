"""The dry run: drive a source's connector once, store nothing (``docs/work/M12-8.md`` decision 9).

It runs on an enabled or a disabled source. The ``Source`` and the connector are the engine's own
(``engine_source.settled_source``, ``connector_for``): the same secrets under the same binding,
the same guarded fetcher under ``BRAIN_FETCH_ALLOW``, the same local roots and Git mirrors, and the
same view of the known items (``known_binding``, each read in a read-only transaction of its own).

``discover``, then one page of ``changes`` from the beginning, then ``permissions`` and ``fetch``
of the first added or changed items of that page. It writes no row, stores no content, index entry
or checkpoint, opens no run and enqueues no job. No connection is held while the connector works.
What the connector returns is untrusted (spec D11): it is counted and dropped.

The time-out cancels the connector. One that swallows the cancellation is stopped after the call
it is in; one that blocks the event loop cannot be stopped.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Final

from brain.config import Settings
from brain.core import engine_source, known_binding
from brain.core.connector_api import Change, ConnectorError, ItemRef, Source, registered_types
from brain.core.content_ledger import ConnectionProvider
from brain.core.engine_errors import SourceChanging
from brain.core.secret_ahead import SecretThreads
from brain.operations.console_body_policy import CHANGED
from brain.operations.console_settings_policy import source_digest
from brain.operations.dry_run_calc import (
    DISCOVER,
    EVIDENCE,
    EVIDENCE_PUBLIC,
    PAGE,
    SAMPLE,
    TIMEOUT,
    Report,
    call_code,
    item_code,
    setting_of,
)
from brain.operations.onboard_confirm import seen
from brain.operations.onboard_source import INVALID, Ref, Refused, live, load

DEFAULT_SAMPLE: Final = 5
MAX_SAMPLE: Final = 20
DEFAULT_TIMEOUT_SECONDS: Final = 120
MAX_TIMEOUT_SECONDS: Final = 900
_SAMPLED_KINDS: Final = ("added", "changed")

logger = logging.getLogger("brain.operations.onboard")


class _Run:
    """One dry run: the report, and the call it is in."""

    def __init__(
        self, connector: known_binding.BoundConnector, source: Source, stored: frozenset[str]
    ) -> None:
        self.stored = stored  # the keys of the stored settings
        self.connector = connector
        self.source = source
        self.report = Report()
        self.call = DISCOVER

    async def discover(self) -> None:
        found = await self.connector.discover(self.source)
        self.report.collections = len(found.collections)
        self.report.items.update(item.status for item in found.items)
        self.report.refuse(entry.refused for entry in found.refused_items)
        self.report.refuse(entry.refused for entry in found.refused_collections)

    async def page(self, sample: int) -> list[ItemRef]:
        """The first page counted; the refs of its first ``sample`` items to read."""
        self.call = PAGE
        batch = await self.connector.changes(self.source, None)
        self.report.changes.update(change.kind for change in batch.changes)
        self.report.refuse(entry.refused for entry in batch.refused)
        self.report.complete = batch.complete
        self.report.next_checkpoint = batch.next_checkpoint is not None
        self.report.sampled = self.report.fetched_bytes = 0
        self.call = SAMPLE
        first: dict[str, Change] = {}  # an item that was added, then changed, is read once
        for change in batch.changes:
            if change.kind in _SAMPLED_KINDS and len(first) < sample:
                first.setdefault(change.external_id, change)
        return [change.ref for change in first.values()]

    async def item(self, ref: ItemRef) -> tuple[str, int]:
        """The outcome of one item and the bytes fetched. Content is not fetched for an item
        whose evidence could not be read."""
        try:
            evidence = await self.connector.permissions(self.source, ref)
            fetched = await self.connector.fetch(self.source, ref)
        except ConnectorError as error:
            return item_code(error), 0
        public = any(principal.is_public for principal in evidence.principals)
        return EVIDENCE_PUBLIC if public else EVIDENCE, len(fetched.content)

    async def steps(self, sample: int, timer: asyncio.Timeout) -> None:
        await self.discover()
        if timer.expired():
            return
        for ref in await self.page(sample):
            if timer.expired():
                return
            outcome, size = await self.item(ref)
            if timer.expired():  # the item was cut off: it has no outcome
                return
            self.report.sample(outcome, size)

    async def go(self, sample: int, seconds: float) -> Report:
        timer = asyncio.timeout(seconds)
        try:
            async with timer:
                await self.steps(sample, timer)
        except ConnectorError as error:
            setting = setting_of(error, self.stored)
            self.report.fail(self.call, call_code(error), setting)
        except TimeoutError:
            if not timer.expired():
                raise
        if timer.expired():  # whatever the connector made of the cancellation
            self.report.fail(self.call, TIMEOUT)
        return self.report


async def dry_run(
    connect: ConnectionProvider,
    settings: Settings,
    ref: Ref,
    *,
    sample: int = DEFAULT_SAMPLE,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    expected_digest: str | None = None,
    threads: SecretThreads | None = None,
) -> Report:
    """Drive the connector of the source ``ref`` names. :class:`Refused` for an unknown or removed
    source and for a type this process has not registered. ``connect`` gives a connection that is
    in no transaction.

    With ``expected_digest`` (the console's, with the schedules in it), a row with other settings
    is :class:`Refused` (``changed``) before a connector is built or a secret is read. So is one
    whose settings no person has confirmed: a person who tests them has confirmed them before this
    is called, and nobody else has them tested (``docs/work/M13-29.md`` decision 3). Without a
    digest such a row is refused too (``unconfirmed``). What was compared is what
    is used. The row is loaded and compared again once its credentials were read, as for a job; a
    later change does not reach this run. One that is changed at both looks is ``changed`` as well.

    ``threads`` read the credentials (``secret_ahead``). Whoever runs more than one dry run passes
    its own pair, so that a volume that hangs holds no more than that."""
    if not 0 < timeout_seconds <= MAX_TIMEOUT_SECONDS or not 1 <= sample <= MAX_SAMPLE:
        raise ValueError("the sample or the time-out of a dry run is out of range")

    async def looked_up() -> engine_source.Loaded:
        async with connect() as conn:
            loaded = await load(conn, ref)
        row = live(loaded.row)
        if expected_digest is None:
            seen(row, None)
        elif row.unconfirmed or expected_digest != source_digest(row):
            text = "the settings were changed since they were read"
            raise Refused(CHANGED, text, source_id=row.id)
        if row.connector_type not in registered_types():
            raise Refused(
                INVALID,
                "the source's connector type is not registered",
                field="connector_type",
                source_id=row.id,
            )
        return loaded

    try:
        opened = await engine_source.settled_source(looked_up, settings, threads or SecretThreads())
    except SourceChanging:
        raise Refused(CHANGED, "the source was changed meanwhile, run it again") from None
    assert opened is not None  # a source that is switched off is given too
    row, source = opened[0].row, opened[1]
    connector = known_binding.BoundConnector(
        engine_source.connector_for(row), known_binding.own_connection(connect)
    )
    report = await _Run(connector, source, frozenset(row.config)).go(sample, timeout_seconds)
    fields = {
        "source_id": str(row.id),
        "passed": report.passed,
        "failed_call": report.failed_call,
        "code": report.failed_code,
    }
    logger.info("dry run finished", extra={"fields": fields})
    return report
