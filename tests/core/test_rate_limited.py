"""``RateLimited`` in the connector contract and in ``CheckedConnector`` (``docs/work/M12-20.md``
criteria 1 and 2): the number it keeps, and that only that number of a connector's own error
reaches the core. The last test runs the real worker on real PostgreSQL. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import logging
import pickle
import traceback
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from brain.core.connector_api import (
    CheckedConnector,
    ConnectorError,
    ItemRef,
    ItemTooLarge,
    RateLimited,
    Registry,
)
from brain.testing.fake_connector import FakeBackend, FakeConnector, make_source
from tests.core.engine_support import Rig
from tests.core.test_engine import enqueue, wait_for, working
from tests.core.text_support import CANARY, no_canary_in_any_row

pytestmark = pytest.mark.anyio

TEXT = "the source's rate limit is reached"
METHODS = ("discover", "changes", "fetch", "permissions")


class LyingInt(int):
    def __lt__(self, other: object) -> bool:
        raise RuntimeError(CANARY)

    __gt__ = __lt__


class Own(RateLimited):
    """A connector's subclass with a text and an attribute of its own."""

    def __init__(self, retry_after: object = None) -> None:
        super().__init__(retry_after)
        self.args = (CANARY,)
        self.note = CANARY


class Unreadable(RateLimited):
    def __init__(self) -> None:  # the base would set the attribute
        Exception.__init__(self, CANARY)

    @property
    def retry_after(self) -> int | None:  # type: ignore[override]
        raise RuntimeError(CANARY)


class UnreadableExit(Unreadable):
    @property
    def retry_after(self) -> int | None:  # type: ignore[override]
        raise GeneratorExit(CANARY)


class Both(RateLimited, ItemTooLarge):
    """Also another error of the contract: the limit wins."""


def altered(value: object) -> RateLimited:
    error = RateLimited(5)
    error.retry_after = value  # type: ignore[assignment]
    return error


# --- criterion 1: the value -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        (0, 0),
        (1, 1),
        (86_400, 86_400),
        (-1, 0),
        (86_401, 86_400),
        (10**30, 86_400),
        (None, None),
        (True, None),
        (1.5, None),
        ("60", None),
        (LyingInt(60), None),
    ],
)
def test_the_number_is_whole_seconds_within_a_day_or_none(given: object, kept: int | None) -> None:
    error = RateLimited(given)
    assert error.retry_after == kept
    assert type(error.retry_after) is type(kept)
    assert str(error) == TEXT
    again = pickle.loads(pickle.dumps(error))
    assert type(again) is RateLimited
    assert (again.retry_after, str(again)) == (kept, TEXT)


def test_it_is_a_connector_error_and_needs_no_time() -> None:
    assert issubclass(RateLimited, ConnectorError)
    assert RateLimited().retry_after is None


# --- criterion 2: the guard -----------------------------------------------------------------------


def checked(error: BaseException) -> dict[str, Callable[[], Awaitable[object]]]:
    """The four calls of a checked connector whose every method raises ``error``."""

    class Raising(FakeConnector):
        async def _raise(self, *args: Any) -> Any:
            try:
                raise LookupError(CANARY)
            except LookupError as cause:
                raise error from cause

    for name in METHODS:
        setattr(Raising, name, Raising._raise)
    registry = Registry()
    registry.register("fake", lambda: Raising(FakeBackend()))
    connector: CheckedConnector = registry.get("fake")()
    source, ref = make_source(), ItemRef("a")
    return {
        "discover": lambda: connector.discover(source),
        "changes": lambda: connector.changes(source, None),
        "fetch": lambda: connector.fetch(source, ref),
        "permissions": lambda: connector.permissions(source, ref),
    }


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize(
    ("make", "kept"),
    [
        (lambda: RateLimited(60), 60),
        (lambda: Own(60), 60),
        (lambda: Own(), None),
        (lambda: altered(10**30), 86_400),
        (lambda: altered(CANARY), None),
        (lambda: altered(LyingInt(3)), None),
        (Unreadable, None),
        (UnreadableExit, None),
        (lambda: Both(60), 60),
    ],
    ids=["bare", "own", "own-none", "large", "text", "int-subclass", "raises", "exits", "both"],
)
async def test_only_the_number_of_the_connectors_error_reaches_the_core(
    method: str, make: Callable[[], RateLimited], kept: int | None
) -> None:
    given = make()
    with pytest.raises(RateLimited) as info:
        await checked(given)[method]()
    error = info.value
    assert type(error) is RateLimited
    assert error is not given
    assert error.retry_after == kept
    assert type(error.retry_after) is type(kept)
    assert error.args == (TEXT,)
    assert vars(error) == {"retry_after": kept}
    assert error.__cause__ is None
    assert error.__context__ is None
    assert CANARY not in "".join(traceback.format_exception(error))


async def test_a_cancellation_raised_by_the_read_is_not_swallowed() -> None:
    class Cancelling(Unreadable):
        @property
        def retry_after(self) -> int | None:  # type: ignore[override]
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await checked(Cancelling())["fetch"]()


@pytest.mark.parametrize("make", [lambda: Own(60), Unreadable])
@pytest.mark.parametrize(
    ("kind", "place"),
    [
        ("sync", "changes"),
        ("sync", "fetch"),
        ("sync", "permissions"),
        ("reconcile", "discover"),
        ("reconcile", "fetch"),
        ("reconcile", "permissions"),
    ],
)
async def test_no_text_of_the_connectors_error_reaches_a_log_or_a_row(
    rig: Rig,
    caplog: pytest.LogCaptureFixture,
    kind: str,
    place: str,
    make: Callable[[], RateLimited],
) -> None:
    async def limited() -> None:
        raise make()

    rig.add("a", b"one", "g")
    if place == "changes":
        rig.connector.fail_changes = make()
    elif place == "discover":
        rig.connector.hooks["discovered"] = limited
    else:
        getattr(rig.connector, f"fail_{place}")["a"] = make()
    caplog.set_level(logging.DEBUG)
    job_id = await enqueue(rig, kind, f"{kind}:limited", max_attempts=1)
    async with working(rig):
        job = await wait_for(rig, job_id, ("dead", "succeeded"))
    assert (job.state, job.last_error) == ("dead", "RateLimited")
    [(_, status, counts)] = await rig.runs()
    assert (status, counts["error_class"]) == ("failed", "RateLimited")
    assert await rig.rows("SELECT 1 FROM assets") == []  # the item that met it is not recorded
    await no_canary_in_any_row(rig)
    logged = [repr(vars(record)) + record.getMessage() for record in caplog.records]
    assert logged
    assert not any(CANARY in text for text in logged)


@pytest.mark.parametrize("method", METHODS)
async def test_the_raised_limit_keeps_no_reference_to_the_connector_s_own_error(
    method: str,
) -> None:
    """Its traceback holds the guard's frame; the connector's error, with whatever that carries,
    must not live on in it."""
    own = Own(60)
    with pytest.raises(RateLimited) as caught:
        await checked(own)[method]()
    frames = [
        frame
        for frame, _ in traceback.walk_tb(caught.value.__traceback__)
        if frame.f_globals["__name__"] == "brain.core.connector_registry"
    ]
    assert frames
    assert not any(value is own for frame in frames for value in frame.f_locals.values())
