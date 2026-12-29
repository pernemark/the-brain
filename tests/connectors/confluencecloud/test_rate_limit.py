"""The rate limit at every request (M06-15 criterion 6; M06-9). Synthetic."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from brain.core.connector_api import (
    CheckedConnector,
    ConnectorError,
    ItemRef,
    RateLimited,
    Source,
)

from .server import Cloud, checked, small_model, source

pytestmark = pytest.mark.anyio

Call = Callable[[CheckedConnector, Source], Awaitable[Any]]


def _model() -> Any:
    model = small_model()
    model.nodes["11"].state = "VIEW_RESTRICTED"
    model.nodes["11"].readers = [("group", "leads")]
    return model


CALLS: dict[str, Call] = {
    "discover": lambda c, s: c.discover(s),
    "changes": lambda c, s: c.changes(s, None),
    "page": lambda c, s: c.fetch(s, ItemRef("10", "ENG/x")),
    "attachment": lambda c, s: c.fetch(s, ItemRef("att30", "ENG/x")),
    "permissions": lambda c, s: c.permissions(s, ItemRef("11", "ENG/x")),
}


async def _count(call: Call) -> int:
    cloud = Cloud(_model())
    await call(checked(), source(cloud))
    return len(cloud.sent)


def _limited(cloud: Cloud, at: set[int], header: tuple[tuple[str, str], ...]) -> None:
    cloud.limit = lambda _: header if len(cloud.sent) in at else None


@pytest.mark.parametrize("header", [(("Retry-After", "3600"),), ()])
@pytest.mark.parametrize("name", CALLS)
async def test_a_long_or_unknown_wait_ends_the_call(
    name: str, header: tuple[tuple[str, str], ...]
) -> None:
    for position in range(1, await _count(CALLS[name]) + 1):
        cloud = Cloud(_model())
        _limited(cloud, {position}, header)
        with pytest.raises(RateLimited) as limit:
            await CALLS[name](checked(), source(cloud))
        assert type(limit.value) is RateLimited
        assert limit.value.retry_after == (3600 if header else None)
        assert len(cloud.sent) == position
        assert "CANARY" not in str(limit.value) + repr(limit.value)


@pytest.mark.parametrize("name", CALLS)
async def test_short_waits_are_slept_at_most_three_times(name: str) -> None:
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    wanted = await CALLS[name](checked(), source(Cloud(_model())))
    total = await _count(CALLS[name])
    cloud = Cloud(_model())
    _limited(cloud, {1, 3 if total > 1 else 2, 4}, (("Retry-After", "0"),))
    found = await CALLS[name](checked(sleep), source(cloud))
    assert slept
    assert slept == [1, 1, 1][: len(slept)]
    if name == "permissions":
        assert found.principals == wanted.principals
    elif name != "attachment":
        assert repr(found) == repr(wanted)
    slept.clear()
    cloud = Cloud(_model())
    cloud.limit = lambda _: (("Retry-After", "60"),)
    with pytest.raises(RateLimited):
        await CALLS[name](checked(sleep), source(cloud))
    assert slept == [60, 60, 60]
    assert len(cloud.sent) == 4
    slept.clear()
    cloud.limit = lambda _: (("Retry-After", "61"), ("X-RateLimit-Reset", "1"))
    with pytest.raises(RateLimited):
        await CALLS[name](checked(sleep), source(cloud))
    assert not slept


async def test_the_limit_of_the_download_and_after_it() -> None:
    cloud = Cloud(_model())
    cloud.limit = lambda path: (("Retry-After", "600"),) if "/file/" in path else None
    with pytest.raises(RateLimited):
        await CALLS["attachment"](checked(), source(cloud))


async def test_a_503_with_a_wait_is_no_limit() -> None:
    class Down(Cloud):
        def _answer(self, *given: Any) -> Any:
            return 503, (("Retry-After", "5"),), b""

    with pytest.raises(ConnectorError) as failure:
        await CALLS["discover"](checked(), source(Down(_model())))
    assert not isinstance(failure.value, RateLimited)
