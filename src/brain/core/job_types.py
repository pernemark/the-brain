"""Values and argument checks of the job queue (``brain.core.jobs``): ``Job``, errors, clock.

A clock returns exactly a ``datetime`` with ``tzinfo`` ``datetime.timezone.utc`` (the form
``brain.core.utc_times.to_utc`` produces); anything else is refused, so no naive or foreign-zone
time reaches the database. Error messages are fixed text: no payload, key or error text.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from brain.core.utc_times import to_utc

Clock = Callable[[], datetime]

QUEUED = "queued"
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"  # the last attempt failed and a retry is scheduled at run_after
DEAD = "dead"  # no attempts left
DEFAULT_MAX_ATTEMPTS = 5
MAX_ERROR_CHARS = 2000
MAX_LEASE_SECONDS = 86_400.0
MAX_TEXT_CHARS = 512


class JobError(Exception):
    """A queue call was refused. The message is fixed text."""


class InvalidJob(JobError, ValueError):
    """An argument failed validation before anything was written."""


class LeaseLost(JobError):
    """The caller does not hold the lease (expired, taken over or done); nothing changed."""


def utc_now() -> datetime:
    """The default clock: now, as a ``datetime`` with ``tzinfo`` ``timezone.utc``."""
    return datetime.now(UTC)


@dataclass(frozen=True, repr=False)
class Job:
    """A row of ``jobs``. The payload stays out of ``repr`` (and so out of logs)."""

    id: UUID
    kind: str
    payload: dict[str, Any]
    idempotency_key: str
    state: str
    attempts: int
    max_attempts: int
    run_after: datetime
    lease_owner: str | None
    lease_until: datetime | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime

    def __repr__(self) -> str:
        return f"<Job {self.id} {self.kind} {self.state} attempt {self.attempts}>"


def _utc(value: datetime) -> datetime:
    converted = to_utc(value)
    if converted is None:  # a timestamptz column always has an offset
        raise InvalidJob("database returned a time without a zone")
    return converted


def job_from_row(row: tuple[Any, ...]) -> Job:
    """A ``Job`` from a row in column order; every time is normalised to UTC."""
    return Job(
        id=UUID(str(row[0])),
        kind=row[1],
        payload=row[2],
        idempotency_key=row[3],
        state=row[4],
        attempts=row[5],
        max_attempts=row[6],
        run_after=_utc(row[7]),
        lease_owner=row[8],
        lease_until=None if row[9] is None else _utc(row[9]),
        last_error=row[10],
        created_at=_utc(row[11]),
        updated_at=_utc(row[12]),
    )


def read_clock(clock: Clock) -> datetime:
    """The clock's time, refused unless exactly a ``datetime`` with ``tzinfo`` ``timezone.utc``."""
    value = clock()
    if type(value) is not datetime or value.tzinfo is not UTC:
        raise InvalidJob("the clock must return a datetime with tzinfo timezone.utc")
    return value


def check_text(name: str, value: object) -> str:
    """``value`` if it is a non-blank ``str`` with no NUL and a bounded length."""
    if (
        type(value) is not str
        or not value.strip()
        or "\x00" in value
        or len(value) > MAX_TEXT_CHARS
    ):
        raise InvalidJob(f"{name} must be a non-blank string up to {MAX_TEXT_CHARS} characters")
    return value


def check_lease_seconds(value: object) -> timedelta:
    """``value`` as a duration: an ``int`` or ``float`` above 0 and at most one day."""
    if type(value) is not int and type(value) is not float:
        raise InvalidJob("lease_seconds must be a number above 0 and at most one day")
    if not math.isfinite(value) or not 0 < value <= MAX_LEASE_SECONDS:
        raise InvalidJob("lease_seconds must be a number above 0 and at most one day")
    return timedelta(seconds=value)


def check_kinds(kinds: Collection[str] | None) -> list[str] | None:
    """The kinds as a list (None means every kind); a bare string is refused."""
    if kinds is None:
        return None
    if isinstance(kinds, str):
        raise InvalidJob("kinds must be a collection of kind names, or None for every kind")
    return [check_text("kind", kind) for kind in kinds]


def clean_error(error: object) -> str:
    """``error`` cut to 2000 characters, without NUL or unencodable characters (PostgreSQL text)."""
    if type(error) is not str:
        raise InvalidJob("error must be a string")
    clean = error.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
    return clean[:MAX_ERROR_CHARS]
