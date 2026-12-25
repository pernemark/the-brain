"""What a handler needs and nothing more: settings, a connection provider, the store and the clock.

``connect`` gives a pooled connection per call (``Database.connection``). Every handler holds at
most two at once (its batch transaction and the content store's ledger write), plus the worker's
heartbeat for a moment: the worker refuses a handler count the pool cannot serve
(``brain.core.engine.check_pool``). ``clock`` returns exactly a ``datetime`` with ``timezone.utc``
(``job_types.read_clock``) and is the only source of the times the engine stores.
``secret_threads`` read the credentials of the sources (``secret_ahead.read_ahead``): one pair for
every job of the process.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

from brain.config import Settings
from brain.core.content_ledger import ConnectionProvider
from brain.core.content_store import ContentStore
from brain.core.job_types import Clock, InvalidJob, Job
from brain.core.secret_ahead import SecretThreads


@dataclass(frozen=True)
class Env:
    settings: Settings
    connect: ConnectionProvider
    store: ContentStore
    clock: Clock
    secret_threads: SecretThreads = field(default_factory=SecretThreads, compare=False)


def job_source(job: Job) -> UUID:
    """The source a ``sync`` or ``reconcile`` job names; anything else is an invalid job."""
    value = job.payload.get("source_id")
    if type(value) is not str:
        raise InvalidJob("the job names no source")
    try:
        return UUID(value)
    except ValueError:
        raise InvalidJob("the job names no source") from None
