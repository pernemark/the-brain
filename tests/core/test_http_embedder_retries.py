"""M08-1 criterion 8: retries and classification. A recording ``sleep`` means nothing waits."""

import logging
import socket
import time
from typing import Any

import pytest

from brain.core.embeddings import EmbeddingsFailed
from brain.testing.embeddings_stand_in import EmbeddingsStandIn, Scripted
from tests.core.embeddings_support import Sleeps, embed_texts, http_embedder

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-8-BODY"


async def failing(stand_in: EmbeddingsStandIn, sleeps: Sleeps, **settings: Any) -> EmbeddingsFailed:
    embedder = http_embedder(stand_in.url, sleeps=sleeps, **settings)
    try:
        with pytest.raises(EmbeddingsFailed) as info:
            await embed_texts(embedder)
    finally:
        await embedder.aclose()
    return info.value


async def test_two_503_then_200_succeeds_after_two_sleeps() -> None:
    sleeps = Sleeps()
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(status=503), times=2)
        embedder = http_embedder(stand_in.url, sleeps=sleeps)
        batch = await embed_texts(embedder)
        await embedder.aclose()
        assert len(stand_in.requests) == 3
    assert len(batch.vectors) == 2
    assert sleeps.delays == [0.5, 1.0]


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
async def test_each_retried_status_is_retried_once_more(status: int) -> None:
    sleeps = Sleeps()
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(status=status))
        embedder = http_embedder(stand_in.url, sleeps=sleeps)
        await embed_texts(embedder)
        await embedder.aclose()
        assert len(stand_in.requests) == 2


@pytest.mark.parametrize(
    ("header", "slept"),
    [
        ("2", [2.0]),
        ("0", [0.0]),
        ("3600", [0.5]),
        ("Wed, 21 Oct 2026 07:28:00 GMT", [0.5]),
        ("-1", [0.5]),
    ],
)
async def test_retry_after_replaces_the_delay_only_when_valid(
    header: str, slept: list[float]
) -> None:
    sleeps = Sleeps()
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(status=429, headers=(("Retry-After", header),)))
        embedder = http_embedder(stand_in.url, sleeps=sleeps)
        await embed_texts(embedder)
        await embedder.aclose()
    assert sleeps.delays == slept


async def test_retry_after_is_read_on_429_and_503_only() -> None:
    sleeps = Sleeps()
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(status=500, headers=(("Retry-After", "2"),)))
        embedder = http_embedder(stand_in.url, sleeps=sleeps)
        await embed_texts(embedder)
        await embedder.aclose()
    assert sleeps.delays == [0.5]


@pytest.mark.parametrize(
    ("status", "reason"), [(500, "unavailable"), (503, "unavailable"), (429, "rate_limited")]
)
async def test_the_last_failure_names_the_reason_after_the_last_attempt(
    status: int, reason: str
) -> None:
    sleeps = Sleeps()
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(status=status), times=3)
        error = await failing(stand_in, sleeps)
        assert len(stand_in.requests) == 3
    assert error.reason == reason
    assert sleeps.delays == [0.5, 1.0]  # no sleep after the last attempt


async def test_attempts_follow_the_setting() -> None:
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(status=500), times=5)
        await failing(stand_in, Sleeps(), embeddings_max_attempts=5)
        assert len(stand_in.requests) == 5
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(status=500), times=5)
        await failing(stand_in, Sleeps(), embeddings_max_attempts=1)
        assert len(stand_in.requests) == 1


@pytest.mark.parametrize("status", [401, 403])
async def test_unauthorised_is_not_retried(status: int) -> None:
    sleeps = Sleeps()
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(status=status), times=3)
        error = await failing(stand_in, sleeps)
        assert len(stand_in.requests) == 1
    assert error.reason == "unauthorised"
    assert sleeps.delays == []


@pytest.mark.parametrize("status", [300, 301, 400, 404, 413, 422, 418, 501])
async def test_every_other_status_is_rejected_and_not_retried(status: int) -> None:
    sleeps = Sleeps()
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(status=status), times=3)
        error = await failing(stand_in, sleeps)
        assert len(stand_in.requests) == 1
    assert (error.reason, sleeps.delays) == ("rejected", [])


async def test_a_stall_is_a_time_out_after_every_attempt() -> None:
    sleeps = Sleeps()
    started = time.monotonic()
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(delay=30.0), times=3)
        error = await failing(stand_in, sleeps, embeddings_timeout_seconds=0.2)
        assert len(stand_in.requests) == 3
    assert error.reason == "timeout"
    assert time.monotonic() - started < 2.0


async def test_a_slow_body_is_bound_by_the_same_time_out() -> None:
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(delay=30.0, body=b"{}"), times=2)
        error = await failing(
            stand_in, Sleeps(), embeddings_timeout_seconds=0.2, embeddings_max_attempts=2
        )
    assert error.reason == "timeout"


async def test_a_body_that_drips_in_is_cut_by_the_whole_attempt_time_out() -> None:
    started = time.monotonic()
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(body=b" " * 40, content_length=False, drip=0.1), times=2)
        error = await failing(
            stand_in, Sleeps(), embeddings_timeout_seconds=0.4, embeddings_max_attempts=2
        )
    assert error.reason == "timeout"  # each byte arrives within the read time-out, the sum does not
    assert time.monotonic() - started < 3.0


async def test_a_closed_port_is_unavailable() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    sleeps = Sleeps()
    embedder = http_embedder(f"http://127.0.0.1:{port}", sleeps=sleeps)
    with pytest.raises(EmbeddingsFailed) as info:
        await embed_texts(embedder)
    await embedder.aclose()
    assert info.value.reason == "unavailable"
    assert sleeps.delays == [0.5, 1.0]


async def test_a_connection_closed_with_no_answer_is_unavailable_and_retried() -> None:
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(close=True), times=3)
        error = await failing(stand_in, Sleeps())
        assert len(stand_in.requests) == 3
    assert error.reason == "unavailable"


async def test_each_failed_attempt_logs_one_fixed_line(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(status=503), times=3)
        await failing(stand_in, Sleeps())
    ours = [r for r in caplog.records if r.name == "brain.core.http_embedder"]
    assert [(r.levelno, r.fields) for r in ours] == [  # type: ignore[attr-defined]
        (logging.INFO, {"reason": "unavailable", "attempt": 1, "status": 503}),
        (logging.INFO, {"reason": "unavailable", "attempt": 2, "status": 503}),
        (logging.WARNING, {"reason": "unavailable", "attempt": 3, "status": 503}),
    ]
    assert {r.getMessage() for r in ours} == {"embeddings attempt failed"}


async def test_no_path_keeps_the_body_a_header_or_the_port(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    leaky = {"X-Reason": CANARY}
    cases = [
        Scripted(status=500, reason=CANARY, headers=tuple(leaky.items()), body=CANARY.encode()),
        Scripted(
            status=429, reason=CANARY, headers=(("Retry-After", CANARY),), body=CANARY.encode()
        ),
        Scripted(status=401, reason=CANARY, body=CANARY.encode()),
        Scripted(status=400, reason=CANARY, body=CANARY.encode()),
        Scripted(status=200, reason=CANARY, body=CANARY.encode()),
        Scripted(status=200, reason=CANARY, body=b'{"data":"' + CANARY.encode() + b'"}'),
        Scripted(status=302, reason=CANARY, headers=(("Location", "/" + CANARY),)),
        Scripted(close=True),
    ]
    for case in cases:
        with EmbeddingsStandIn(8) as stand_in:
            stand_in.queue(case, times=3)
            error = await failing(stand_in, Sleeps())
            port = str(stand_in.port)
        seen = [error, error.__cause__, error.__context__]
        assert error.__cause__ is None
        assert error.__context__ is None
        text = " ".join(str(e) + repr(e) for e in seen)
        logs = " ".join(" ".join(str(v) for v in vars(r).values()) for r in caplog.records)
        assert CANARY not in text + logs
        assert port not in text
        assert f":{port}" not in logs
