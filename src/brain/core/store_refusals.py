"""The refusals of the content store in one attempt of a run, and when it is asked no more
(``docs/work/M12-95.md`` decision 1).

A store that takes no ``put`` must not hold up what needs no store: withdrawn rights and deletions.
So a refusal does not end the attempt. ``Refusals.fetch`` gives ``None`` for an item whose content
was not stored, and the caller writes what decision 2 says. One refusal does not say that the store
is down, since it may refuse one object for good: the next content is tried, until three in a row or
ten in all were refused. From then on nothing is fetched. A store that does not answer takes about
45 seconds for each.

Only ``ContentStoreError`` is a refusal. An error of the database, one in the ledger's steps of a
``put`` too, is raised, and so are a rate limit and a cancellation. Only content that was stored
starts the count in a row again: a fetch that brings none says nothing about the store.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from uuid import UUID

from brain.core.connector_api import ItemRef, Source
from brain.core.content_store import ContentStore, ContentStoreError
from brain.core.engine_counts import class_name
from brain.core.item_reads import Fetch, FetchMeter, ItemCalls, fetch_item

logger = logging.getLogger(__name__)

NOT_STORED = "not_stored"  # how a run counts an item that its new content did not reach
MOST_IN_A_ROW = 3
MOST_IN_ALL = 10


@dataclass
class Refusals:
    error: ContentStoreError | None = None  # the first
    left: int = 0  # items whose content was not stored, also those not fetched any more
    in_all: int = 0
    in_a_row: int = 0

    @property
    def stopped(self) -> bool:
        return self.in_a_row >= MOST_IN_A_ROW or self.in_all >= MOST_IN_ALL

    async def fetch(
        self,
        connector: ItemCalls,
        source: Source,
        ref: ItemRef,
        store: ContentStore,
        meter: FetchMeter,
    ) -> Fetch | None:
        """``fetch_item``; ``None`` when the store refused the content, or is asked no more."""
        if not self.stopped:
            try:
                fetch = await fetch_item(connector, source, ref, store, meter)
            except ContentStoreError as error:
                self._refused(error)
            else:
                if fetch.content is not None:
                    self.in_a_row = 0
                return fetch
        self.left += 1
        return None

    def _refused(self, error: ContentStoreError) -> None:
        self.in_all += 1
        self.in_a_row += 1
        if self.error is None:
            # Raised at the end of the attempt. Until then it holds neither the content, through
            # the frames of its traceback, nor what the client of the store said.
            error.__traceback__ = error.__cause__ = error.__context__ = None
            self.error = error

    def log(self, source_id: UUID) -> None:
        """One warning for the attempt, if the store refused anything: no item, key or text."""
        if self.error is not None:
            logger.warning(
                "the content store refused a write: items were left without their new content",
                extra={
                    "fields": {
                        "source_id": str(source_id),
                        "count": self.left,
                        "error": class_name(self.error),
                    }
                },
            )
