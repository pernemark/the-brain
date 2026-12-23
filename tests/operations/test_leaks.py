"""Nothing but ids, enumerations and counts leaves the operator app (M12-1 criterion 5).

Canaries ``LEAK-CANARY-<random hex>`` are seeded into every text column the scrape could reach
(source name, configuration and schedule; job payload, idempotency key, lease owner and last error;
a run's job key, a counts key and a connector-chosen error class; a service identity's
description). A successful scrape, a 401, a 403 and a 503 (an injected query fault whose error text
holds a canary) must leave none of them in the response, in any log record at DEBUG (formatted by
the JSON formatter, and every attribute, exception, traceback and chained exception of the raw
record) or in ``repr``/``str`` of any object the app holds.
"""

from __future__ import annotations

import logging
import secrets
import traceback
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI

from brain.core.log import JsonFormatter
from brain.core.pipeline_trigger import trigger_key
from brain.operations import cost_metrics, ingestion_metrics
from tests.operations.support import (
    NOW,
    AConn,
    CountingConnections,
    build,
    job,
    operator,
    run,
    source,
)

pytestmark = pytest.mark.anyio


def canary() -> str:
    return f"LEAK-CANARY-{secrets.token_hex(8)}"


class Capture(logging.Handler):
    """Every record at DEBUG, kept as text: formatted, attributes, exceptions and their chains."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.texts: list[str] = []
        self.formatter_ = JsonFormatter()

    def emit(self, record: logging.LogRecord) -> None:
        self.texts.append(self.formatter_.format(record))
        self.texts.append(repr(record.__dict__))
        self.texts.append(record.getMessage())
        if record.exc_info and record.exc_info[1] is not None:
            error = record.exc_info[1]
            self.texts.extend(traceback.format_exception(error, chain=True))
            for linked in (error.__context__, error.__cause__):
                if linked is not None:
                    self.texts.append(repr(linked) + str(linked))


@pytest.fixture
def capture() -> Iterator[Capture]:
    handler = Capture()
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield handler
    finally:
        root.removeHandler(handler)
        root.setLevel(level)


async def seed(conn: AConn) -> list[str]:
    marks = [canary() for _ in range(12)]
    name, config, schedule, payload, key, owner, error, job_key, count_key, desc = marks[:10]
    error_class = f"LeakCanaryError{secrets.token_hex(8)}"
    marks.append(error_class)
    src = await source(conn, "web", name, config={"url": config}, schedule=schedule)
    await job(conn, "sync", "running", NOW - timedelta(minutes=5), key=key, lease_owner=owner)
    await job(
        conn,
        "extract",
        "failed",
        NOW - timedelta(minutes=9),
        key=marks[10],
        payload={"source": payload},
        last_error=error,
    )
    await run(
        conn,
        src,
        "incremental",
        "failed",
        NOW - timedelta(hours=1),
        counts={count_key: 1, "error_class": error_class},
        job_key=job_key,
    )
    await run(conn, src, "backfill", "succeeded", NOW - timedelta(hours=2), job_key=marks[11])
    await pipeline_jobs(conn, src, marks)
    await conn.execute("INSERT INTO job_costs VALUES (%s, 'sync', 'failed', 1, 2)", (src,))
    await operator(conn, description=desc)
    return marks


async def pipeline_jobs(conn: AConn, src: UUID, marks: list[str]) -> None:
    """The backfill run's jobs, with canaries in their payload and error, and a second run whose
    job is dead: every ingestion family (M12-2) is exported from these rows."""
    payload, error, job_key = canary(), canary(), canary()
    marks.extend((payload, error, job_key))
    await run(conn, src, "incremental", "succeeded", NOW - timedelta(minutes=3), job_key=job_key)
    cursor = await conn.execute("SELECT id, kind FROM sync_runs WHERE status = 'succeeded'")
    ids = {kind: run_id for run_id, kind in await cursor.fetchall()}
    for kind, state, run_id in (
        ("index", "succeeded", ids["backfill"]),
        ("code_index", "succeeded", ids["backfill"]),
        ("index", "dead", ids["incremental"]),
    ):
        await job(
            conn,
            kind,
            state,
            NOW - timedelta(minutes=2),
            key=trigger_key(kind, run_id),
            payload={"source_id": str(src), "run_id": str(run_id), "extra": payload},
            last_error=error,
        )


def held_texts(app: FastAPI) -> list[str]:
    """``repr`` and ``str`` of the app, its state, its routes' endpoints and what they close over,
    and the attributes of those, one level down."""
    objects: list[Any] = [app, app.state, *app.router.routes]
    for route in app.router.routes:
        endpoint = getattr(route, "endpoint", None)
        for cell in getattr(endpoint, "__closure__", None) or ():
            objects.append(cell.cell_contents)
    for item in list(objects):
        objects.extend(vars(item).values() if hasattr(item, "__dict__") else ())
    return [repr(item) + str(item) for item in objects]


def leaked(marks: list[str], texts: list[str]) -> list[str]:
    return [mark for mark in marks if any(mark in text for text in texts)]


def response_text(response: httpx.Response) -> str:
    return f"{response.status_code} {response.headers.multi_items()!r} {response.text}"


class Faulty:
    """Delegates to a connection; the jobs query fails with a canary in the database's error."""

    def __init__(self, inner: Any, mark: str) -> None:
        self._inner = inner
        self._mark = mark

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        if "FROM jobs" in str(query):
            await self._inner.execute("SELECT %s::int", (self._mark,))
        return await self._inner.execute(query, params)


async def test_no_canary_leaves_through_any_answer_log_or_held_object(
    db_url: str, aconn: AConn, capture: Capture
) -> None:
    marks = await seed(aconn)
    fault = canary()
    marks.append(fault)
    harness = build(db_url)
    faulty = build(
        db_url,
        fake=harness.fake,
        connections=CountingConnections(db_url, wrap=lambda conn: Faulty(conn, fault)),
    )
    token = harness.token()
    answers = [
        await harness.get(token),
        await harness.get(),
        await harness.get(harness.token("user", "alice")),
        await faulty.get(token),
    ]
    assert [a.status_code for a in answers] == [200, 401, 403, 503]
    assert "brain_sync_runs{" in answers[0].text  # the control: the seeded rows are read
    for family in (*ingestion_metrics.FAMILIES, *cost_metrics.FAMILIES):  # and the newer rows
        assert f"{family.name}{{" in answers[0].text
    assert leaked(marks, [response_text(a) for a in answers]) == []
    assert any("InvalidTextRepresentation" in text for text in capture.texts)  # the control
    assert leaked(marks, capture.texts) == []
    assert leaked(marks, held_texts(harness.app) + held_texts(faulty.app)) == []
    assert all("LeakCanaryError" not in text for text in [answers[0].text, *capture.texts])


async def test_a_connector_type_that_needs_escaping_appears_only_escaped(
    db_url: str, aconn: AConn
) -> None:
    mark = canary()
    raw_type = f'we"b\nü\\{mark}'
    await source(aconn, raw_type, "synthetic-escaped")
    await operator(aconn)
    harness = build(db_url)
    body = (await harness.get(harness.token())).text
    assert f'connector_type="we\\"b\\nü\\\\{mark}"' in body
    assert raw_type not in body
    assert 'we"b' not in body.replace('we\\"b', "")
