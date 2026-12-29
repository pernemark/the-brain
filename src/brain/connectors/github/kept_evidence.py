"""One read of a repository's record and evidence, shared by its items for at most a minute
(``docs/work/M05-22.md`` decisions 4 and 5).

:class:`KeptEvidence` is owned by one connector instance (one attempt of one job). For a repository
it keeps one :class:`Observed`: its record and the complete ``PermissionEvidence`` made from that
same record. The two are only given together. The evidence keeps the ``read_at`` it was made with,
so its age stays that of the real read (D5).

A pair is given again only for an equal source id and configuration, and up to
:data:`EVIDENCE_MAX_AGE` after the moment just before its first request (a monotonic clock).

**Observations.** Every call that asks GitHub about a repository runs in :meth:`observing`: a
``fetch`` of an item of it, every ``permissions()`` that reads its record, and, for all repositories
at once, ``changes`` and ``discover``. On entry, before any request, it drops the pair, and with it
the right of every read still in progress to be kept. Whatever the call ends with, nothing of
before it is given again. A read is kept only if no other observation of the repository was running
when it began and none began before it ended. So an item never gets evidence older than content or
access that the platform has observed since (D13), in whatever order two calls overlap.

``still_gives`` (``still_reads``, ``docs/work/M05-24.md`` decision 4) is not an observation: it
answers for an item after its permissions were read, and neither uses nor drops the pair. Only an
answer of it that says less (403, 404, 410, or a record that does not bind) calls :meth:`drop`.

A read that raises is never kept: an unknown, a gone, a denied, a limit, any other error and a
cancellation leave nothing. In memory only, for at most :data:`MAX_KEPT` repositories, the
oldest dropped first. No ``repr``, log record or error holds any of it.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass

from brain.connectors.github.kept_inventory import Monotonic
from brain.core.connector_api import PermissionEvidence, Source

EVIDENCE_MAX_AGE = 60.0  # seconds
MAX_KEPT = 16


@dataclass(frozen=True, repr=False)
class Observed:
    """A repository's record and the complete evidence made from it. ``repr`` shows nothing."""

    record: dict[str, object]
    evidence: PermissionEvidence

    def __repr__(self) -> str:
        return "<Observed>"


@dataclass(frozen=True, repr=False)
class _Kept:
    source_id: object
    config: Mapping[str, object]
    pair: Observed
    read_at: float

    def __repr__(self) -> str:
        return "<Kept>"


class KeptEvidence:
    """What one connector instance keeps of the repositories it read (module docstring)."""

    __slots__ = ("_alone", "_kept", "_now", "_running")

    def __init__(self, now: Monotonic | None = None) -> None:
        self._now: Monotonic = time.monotonic if now is None else now
        self._kept: dict[int, _Kept] = {}  # the oldest first
        self._running: Counter[int | None] = Counter()  # observations; None: of all repositories
        self._alone: dict[int, object] = {}  # the observation that no other one has overlapped

    def __repr__(self) -> str:
        return "<KeptEvidence>"

    def get(self, source: Source, repository_id: int) -> Observed | None:
        """The pair kept for ``source``, or None when the repository has to be read."""
        kept = self._kept.get(repository_id)
        if kept is None or kept.source_id != source.id or kept.config != source.config:
            return None
        if self._now() - kept.read_at > EVIDENCE_MAX_AGE:
            return None
        return kept.pair

    def drop(self, repository_id: int | None) -> None:
        """Forget the pair of the repository (None: of every one), and keep no read in progress."""
        if repository_id is None:
            self._kept.clear()
            self._alone.clear()
        else:
            self._kept.pop(repository_id, None)
            self._alone.pop(repository_id, None)

    @contextmanager
    def observing(self, repository_id: int | None) -> Iterator[None]:
        """Around a call that asks GitHub about the repository (None: about any)."""
        self.drop(repository_id)
        self._running[repository_id] += 1
        try:
            yield
        finally:
            self._running[repository_id] -= 1
            if not self._running[repository_id]:
                del self._running[repository_id]

    async def read(
        self, source: Source, repository_id: int, call: Callable[[], Awaitable[Observed]]
    ) -> Observed:
        """``await call()``, a new read of the repository, kept if it may be."""
        began = self._now()
        mark = object()
        alone = not self._running[repository_id] and not self._running[None]
        with self.observing(repository_id):
            if alone:
                self._alone[repository_id] = mark
            try:
                pair = await call()
                if self._alone.get(repository_id) is mark:
                    self._keep(repository_id, _Kept(source.id, source.config, pair, began))
            finally:
                if self._alone.get(repository_id) is mark:
                    del self._alone[repository_id]
        return pair

    def _keep(self, repository_id: int, kept: _Kept) -> None:
        self._kept[repository_id] = kept  # after the others: ``observing`` took the old one out
        while len(self._kept) > MAX_KEPT:
            del self._kept[next(iter(self._kept))]
