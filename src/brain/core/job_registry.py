"""The job-handler registry: which handler runs each job kind, and what triggers each pipeline kind.

A pipeline package (extraction, indexing, relationships, reindex) adds one ``JobHandler`` to the
registrations the composition root passes to ``brain.core.engine``; the core never imports it
(ADR 0003) and there is no global mutable registry. ``build`` returns an immutable ``JobRegistry``
from the core's own handlers (``sync``, ``reconcile``) and those registrations. A registration says
when its job is enqueued (``after``):

- ``AFTER_RUN``: when a sync or reconcile run succeeds, in the transaction that marks it
  ``succeeded`` (``brain.core.pipeline_trigger``); also when the last attempt of its job fails with
  an item whose new content was not stored or a question open at a rate limit
  (``brain.core.engine_finish``);
- the kind of another registered pipeline handler: when that kind's job completes for the same run,
  in the transaction that completes it;
- ``None``: never by the core; its owner enqueues it (for example a reindex operation).

Rules every registered handler inherits (M04-11 criterion 13; binding on M07-2, M08-3, M08-5, M09-8,
M09-9 and M12-4):

1. It is idempotent (D8) and level-triggered: it derives its work for the source from the catalog
   and the content store ("current fetched revisions with no record of mine"), never from the
   run's change list. A handler whose output depends on permission evidence (the index terms) also
   derives work from ``assets.current_evidence_id`` ("assets whose current evidence row is not the
   one my record was built from"), never from the revision alone, so a new evidence row with
   unchanged principals and an unchanged revision is still taken up (M08-2 rule 6: it changes
   ``perm_fresh_until``, and a missed refresh drops the document out of candidates). A missed, late
   or repeated trigger is caught up by the next one, and a run's batches committed before it failed
   are taken up by the next run that triggers.
2. It holds at most two pool connections at once (the pool rule of ``engine.check_pool``).
3. It never reads, locks or updates its own ``jobs`` row (amendment M02-11 1).
4. It records failures by class name only, and its own errors carry fixed text.
5. It treats a source that is gone or disabled as nothing to do.
6. It parses its payload with ``pipeline_trigger.trigger_payload`` and does not enqueue its own
   followers: the worker does, in the transaction that completes the job.

No I/O happens here.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from brain.core.worker import Handler

KIND_PATTERN = r"[a-z][a-z0-9_]{0,62}"
AFTER_RUN = "run"
RESERVED = ("sync", "reconcile", "run")
_KIND = re.compile(KIND_PATTERN)


class InvalidRegistration(ValueError):
    """A registration or the registry was refused. The message is fixed text."""


def _is_kind(value: object) -> bool:
    return type(value) is str and _KIND.fullmatch(value) is not None


@dataclass(frozen=True, slots=True)
class JobHandler:
    kind: str
    handler: Handler
    after: str | None = None

    def __post_init__(self) -> None:
        if not _is_kind(self.kind) or self.kind in RESERVED:
            raise InvalidRegistration("the job kind is not a valid pipeline kind")
        if not callable(self.handler):
            raise InvalidRegistration("the handler must be callable")
        if self.after is not None and not _is_kind(self.after):
            raise InvalidRegistration("after must be 'run', a pipeline kind or None")


@dataclass(frozen=True, slots=True)
class JobRegistry:
    handlers: Mapping[str, Handler]
    after_run: tuple[str, ...]
    _after: Mapping[str, tuple[str, ...]]

    def followers(self, kind: str) -> tuple[str, ...]:
        """The kinds registered after ``kind``, sorted."""
        return self._after.get(kind, ())


def _check_links(extra: Mapping[str, JobHandler]) -> None:
    for entry in extra.values():
        if entry.after is not None and entry.after != AFTER_RUN and entry.after not in extra:
            raise InvalidRegistration("after names no registered pipeline kind")
        if entry.after == entry.kind:
            raise InvalidRegistration("a kind cannot follow itself")
    for start in extra:
        seen = {start}
        current = extra[start].after
        while current is not None and current != AFTER_RUN:
            if current in seen:
                raise InvalidRegistration("the after links of the pipeline kinds form a cycle")
            seen.add(current)
            current = extra[current].after


def build(core: Mapping[str, Handler], extra: Iterable[JobHandler]) -> JobRegistry:
    """The registry of ``core`` and ``extra``, copied (later changes to either change nothing)."""
    own = dict(core)
    entries: dict[str, JobHandler] = {}
    for entry in extra:
        if type(entry) is not JobHandler:
            raise InvalidRegistration("a registration must be a JobHandler")
        if entry.kind in entries:
            raise InvalidRegistration("a kind is registered twice")
        if entry.kind in own:
            raise InvalidRegistration("a kind is also a core kind")
        entries[entry.kind] = entry
    _check_links(entries)
    after: dict[str, list[str]] = {}
    for entry in entries.values():
        if entry.after is not None and entry.after != AFTER_RUN:
            after.setdefault(entry.after, []).append(entry.kind)
    handlers = own | {kind: entry.handler for kind, entry in entries.items()}
    return JobRegistry(
        handlers=MappingProxyType(handlers),
        after_run=tuple(sorted(k for k, e in entries.items() if e.after == AFTER_RUN)),
        _after=MappingProxyType({k: tuple(sorted(v)) for k, v in after.items()}),
    )
