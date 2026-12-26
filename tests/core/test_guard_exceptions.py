"""M02-12 criterion 9: one decision for a ``BaseException`` in every guard.

The five guards are ``CheckedConnector._guard`` (through a connector method), the rebuild's
``_rebuilt`` (through connector code that runs while a value is rebuilt), the registry guard
(through a factory), ``brain.core.identity.authenticate`` and ``map_principals`` (through an
adapter). Each is driven by the same exceptions; each must give its own fixed-text error or let
the same object propagate, as ``brain.core.guard_exceptions`` decides. Synthetic data only.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any, NoReturn

import pytest

from brain.core import connector_rebuild
from brain.core.connector_api import (
    Change,
    ChangeBatch,
    Checkpoint,
    ConnectorError,
    ContractViolation,
    FetchedItem,
    ItemRef,
    Registry,
    RegistryError,
    Source,
)
from brain.core.connector_registry import CheckedConnector
from brain.core.identity import (
    AuthenticationFailed,
    AuthenticationUndecided,
    Caller,
    DirectoryIdentity,
    MappingUnavailable,
    authenticate,
    map_principals,
)
from brain.core.principals import Principal
from brain.testing.fake_connector import FakeBackend, FakeConnector, make_source

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-9"
Raiser = Callable[[], NoReturn]
Runner = Callable[[Raiser], Awaitable[object]]


class Boom(BaseException):
    """A ``BaseException`` that is not an ``Exception``, with a canary in its text."""


def boom() -> Boom:
    return Boom(CANARY)


class ClaimsInterrupt(Boom):
    """Its ``__class__`` claims ``KeyboardInterrupt``; its real type is a ``Boom``."""

    @property  # type: ignore[misc]
    def __class__(self) -> type:
        return KeyboardInterrupt


class Hiding(BaseExceptionGroup[BaseException]):
    """A group that hides what it holds from every method a subclass can override."""

    @property
    def exceptions(self) -> tuple[BaseException, ...]:
        return (boom(),)

    def split(self, *args: Any) -> Any:
        return None, self

    def subgroup(self, *args: Any) -> Any:
        return None

    def derive(self, excs: Any) -> Any:
        return BaseExceptionGroup("derived", [boom()])


class MyCancel(asyncio.CancelledError):
    pass


# --- the five guards, each driven by adapter or connector code that calls ``raise_it`` ---------


async def via_checked_connector(raise_it: Raiser) -> object:
    class Raises(FakeConnector):
        async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
            raise_it()

    checked = CheckedConnector(Raises(FakeBackend()), "fake", frozenset({"fake"}))
    return await checked.fetch(make_source(), ItemRef("a"))


class RaisingKey(str):
    """A dict key equal in hash to a field name; comparing it runs the connector's code."""

    raise_it: Raiser

    __hash__ = str.__hash__

    def __eq__(self, other: object) -> bool:
        type(self).raise_it()


async def via_rebuild(raise_it: Raiser) -> object:
    class Key(RaisingKey):
        pass

    Key.raise_it = staticmethod(raise_it)
    change = Change("added", "a", "k1", "docs/a.md", "rev-1")
    own = vars(change)
    own[Key("kind")] = own.pop("kind")  # the rebuild's field lookup now compares with this key
    return connector_rebuild.change_batch(ChangeBatch([change], Checkpoint("1"), True))


async def via_registry(raise_it: Raiser) -> object:
    Registry().register("fake", lambda: raise_it())
    return None


class Adapter:
    def __init__(self, raise_it: Raiser) -> None:
        self.raise_it = raise_it

    async def authenticate(self, credentials: str) -> Caller:
        self.raise_it()

    async def principals_for(self, identity: DirectoryIdentity) -> frozenset[Principal]:
        self.raise_it()


async def via_authenticate(raise_it: Raiser) -> object:
    return await authenticate(Adapter(raise_it), "token")


async def via_map_principals(raise_it: Raiser) -> object:
    return await map_principals(Adapter(raise_it), DirectoryIdentity("alice"))


GUARDS: dict[str, tuple[Runner, type[Exception], str]] = {
    "CheckedConnector": (via_checked_connector, ConnectorError, "the connector failed"),
    "rebuild": (via_rebuild, ContractViolation, "changes returned an invalid batch"),
    "registry": (via_registry, RegistryError, "the connector factory failed"),
    "authenticate": (via_authenticate, AuthenticationFailed, "authentication failed"),
    "map_principals": (
        via_map_principals,
        MappingUnavailable,
        "the mapping provider is unavailable",
    ),
}
guards = pytest.mark.parametrize(("run", "fixed", "text"), GUARDS.values(), ids=GUARDS.keys())


def raising(error: BaseException) -> Raiser:
    def raise_it() -> NoReturn:
        raise error

    return raise_it


async def outcome(run: Runner, error: BaseException) -> BaseException:
    with pytest.raises(BaseException) as info:  # noqa: PT011  # every guard's answer is checked
        await run(raising(error))
    return info.value


def assert_fixed(result: BaseException, fixed: type[Exception], text: str) -> None:
    assert type(result) is fixed
    assert str(result) == text
    assert CANARY not in str(result)
    assert CANARY not in repr(result)
    assert result.__cause__ is None
    assert result.__context__ is None


async def while_cancelling(run: Runner, error: BaseException) -> BaseException:
    """``run`` inside a task whose cancellation is in progress (``cancelling()`` is 1)."""
    caught: list[BaseException] = []

    async def body() -> None:
        task = asyncio.current_task()
        assert task is not None
        task.cancel()  # delivered at the next suspension; nothing in the guard suspends first
        try:
            await run(raising(error))
        except BaseException as result:  # recorded; checked by the caller
            caught.append(result)

    task = asyncio.create_task(body())
    with suppress(asyncio.CancelledError):
        await task
    return caught[0]


# --- a BaseException that is not an Exception gets the fixed answer -------------------------------


@guards
@pytest.mark.parametrize("make", [boom, lambda: GeneratorExit(CANARY), lambda: ClaimsInterrupt()])
async def test_a_base_exception_gets_the_fixed_answer(
    run: Runner, fixed: type[Exception], text: str, make: Callable[[], BaseException]
) -> None:
    # Mutations: revert the guard to `except Exception` (Boom and GeneratorExit escape); classify
    # with isinstance (ClaimsInterrupt propagates).
    assert_fixed(await outcome(run, make()), fixed, text)


@guards
@pytest.mark.parametrize(
    "make", [asyncio.CancelledError, KeyboardInterrupt, SystemExit, MyCancel], ids=repr
)
async def test_cancellation_and_exits_propagate_as_the_same_object(
    run: Runner, fixed: type[Exception], text: str, make: Callable[[], BaseException]
) -> None:
    # Mutation: drop the re-raise of CancelledError; the CancelledError cases turn red.
    error = make()
    assert await outcome(run, error) is error


def nested(error: BaseException) -> BaseExceptionGroup[BaseException]:
    return BaseExceptionGroup("outer", [boom(), BaseExceptionGroup("inner", [error])])


@guards
@pytest.mark.parametrize(
    "make",
    [
        lambda: BaseExceptionGroup("g", [boom(), KeyboardInterrupt()]),
        lambda: nested(KeyboardInterrupt()),
        lambda: nested(SystemExit()),
        lambda: Hiding("hiding", [KeyboardInterrupt()]),
        lambda: nested(Hiding("hiding", [SystemExit()])),
    ],
    ids=["group", "nested", "nested exit", "hiding subclass", "nested hiding subclass"],
)
async def test_a_group_holding_an_exit_propagates(
    run: Runner, fixed: type[Exception], text: str, make: Callable[[], BaseException]
) -> None:
    # Mutation: read group.exceptions, or call split/subgroup: the hiding cases turn red.
    error = make()
    assert await outcome(run, error) is error


@guards
@pytest.mark.parametrize(
    "make",
    [
        lambda: BaseExceptionGroup("g", [ClaimsInterrupt()]),
        lambda: BaseExceptionGroup("g", [boom()]),
        lambda: BaseExceptionGroup("g", [asyncio.CancelledError()]),
        lambda: nested(asyncio.CancelledError()),
    ],
    ids=["member claims KeyboardInterrupt", "only Boom", "CancelledError", "nested CancelledError"],
)
async def test_a_group_without_an_exit_and_no_cancellation_gets_the_fixed_answer(
    run: Runner, fixed: type[Exception], text: str, make: Callable[[], BaseException]
) -> None:
    # Mutations: classify members with isinstance (the first case propagates); let a group
    # holding CancelledError propagate whatever cancelling() says (the last two propagate).
    assert_fixed(await outcome(run, make()), fixed, text)


@guards
@pytest.mark.parametrize(
    "make",
    [
        lambda: BaseExceptionGroup("g", [asyncio.CancelledError()]),
        lambda: nested(asyncio.CancelledError()),
        boom,
    ],
    ids=["CancelledError group", "nested CancelledError group", "bare Boom"],
)
async def test_while_the_task_is_cancelled_it_propagates(
    run: Runner, fixed: type[Exception], text: str, make: Callable[[], BaseException]
) -> None:
    # Mutation: convert every group, or every bare Boom, regardless of cancelling().
    error = make()
    assert await while_cancelling(run, error) is error


# --- the identity guards' own time-out ----------------------------------------------------------


class Stalls:
    """Sleeps past the guard's time-out, then answers the guard's cancellation with ``answer``."""

    def __init__(self, answer: Callable[[], BaseException] | None) -> None:
        self.answer = answer

    async def _stall(self) -> NoReturn:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            if self.answer is None:
                raise
            raise self.answer() from None
        raise AssertionError("not reached")

    async def authenticate(self, credentials: str) -> Caller:
        await self._stall()

    async def principals_for(self, identity: DirectoryIdentity) -> frozenset[Principal]:
        await self._stall()


async def timed_authenticate(adapter: Stalls) -> object:
    return await authenticate(adapter, "token", timeout_seconds=0.01)


async def timed_map(adapter: Stalls) -> object:
    return await map_principals(adapter, DirectoryIdentity("alice"), timeout_seconds=0.01)


TIMED: dict[str, tuple[Callable[[Stalls], Awaitable[object]], type[Exception], str]] = {
    "authenticate": (timed_authenticate, AuthenticationUndecided, "authentication failed"),
    "map_principals": (timed_map, MappingUnavailable, "the mapping provider is unavailable"),
}
timed = pytest.mark.parametrize(("call", "fixed", "text"), TIMED.values(), ids=TIMED.keys())


def current_cancelling() -> int:
    task = asyncio.current_task()
    assert task is not None
    return task.cancelling()


@timed
@pytest.mark.parametrize(
    "answer",
    [
        None,
        asyncio.CancelledError,
        lambda: BaseExceptionGroup("g", [asyncio.CancelledError()]),
        lambda: BaseExceptionGroup("g", [boom()]),
        boom,
    ],
    ids=["no answer", "a fresh CancelledError", "CancelledError group", "Boom group", "bare Boom"],
)
async def test_after_the_guards_own_time_out_the_answer_is_the_time_out_answer(
    call: Callable[[Stalls], Awaitable[object]],
    fixed: type[Exception],
    text: str,
    answer: Callable[[], BaseException] | None,
) -> None:
    # Mutations: decide with cancelling() inside the time-out context, before it exits (the
    # groups and the bare Boom propagate); let a CancelledError group propagate regardless.
    with pytest.raises(fixed) as info:
        await call(Stalls(answer))
    assert_fixed(info.value, fixed, text)
    assert current_cancelling() == 0


@timed
async def test_a_cancelled_error_subclass_after_the_time_out_propagates(
    call: Callable[[Stalls], Awaitable[object]], fixed: type[Exception], text: str
) -> None:
    # Python 3.12: asyncio.timeout converts only a CancelledError of exactly that class, so a real
    # subclass propagates as a cancellation, by intent (cancellation is never swallowed).
    raised: list[BaseException] = []

    def answer() -> BaseException:
        raised.append(MyCancel())
        return raised[-1]

    with pytest.raises(MyCancel) as info:
        await call(Stalls(answer))
    assert info.value is raised[0]
    assert current_cancelling() == 0


async def test_a_sync_guard_outside_an_event_loop_reads_no_cancellation() -> None:
    from brain.core import guard_exceptions

    assert await asyncio.to_thread(guard_exceptions.cancelling) == 0
