"""The SMB time limits and cancellation (``docs/work/M04-20.md`` decision 5, criterion 4), through
the relay: a server that says nothing, one that keeps saying ``STATUS_PENDING``, and a call
cancelled while either does so. The limits are shortened; each case also fails, by its own bound,
if the call goes on. Every injected frame is synthetic.
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import anyio
import pytest

from brain.connectors.files import smb_backend, smb_limits
from brain.connectors.files.backend import BackendFailure, open_backend
from brain.connectors.files.errors import RootUnavailable
from brain.connectors.files.smb_wire import WireFailure
from brain.core.connector_api import Source
from brain.testing.fake_fetch import replay_fetcher
from tests.connectors.files import smb_frames, smb_support, support
from tests.connectors.files.smb_relay import Relay, framed
from tests.connectors.files.smb_support import Area, Connects, Wires

pytestmark = pytest.mark.anyio

ASYNC = 0x2
MESSAGE_ID = slice(24, 32)
# The positions of the server's frames, in order.
NEGOTIATE_AT, CHALLENGE_AT, FINAL_AT, TREE_AT = range(4)
SETUP = [NEGOTIATE_AT, CHALLENGE_AT, FINAL_AT, TREE_AT]
SETUP_IDS = ["negotiate", "first session setup", "last session setup", "tree connect"]
LIMIT = 2
SLACK = 1.9  # under LIMIT, so a second wait of LIMIT after the first one fails the test
HANG = 20  # what ends a test whose call goes on


@pytest.fixture
def area() -> Iterator[Area]:
    yield from smb_support.area_fixture()


@pytest.fixture
def relay(area: Area) -> Iterator[Relay]:
    with Relay(area.stand.host, area.stand.port) as running:
        yield running


@pytest.fixture
def connects(relay: Relay, monkeypatch: pytest.MonkeyPatch) -> Connects:
    # The relay opens its own connection to the stand-in; it is not the backend's.
    recorder = Connects(monkeypatch)
    relay.connect = recorder.original
    return recorder


@pytest.fixture
def wires(monkeypatch: pytest.MonkeyPatch) -> Wires:
    return smb_support.count_wires(monkeypatch)


@pytest.fixture
def short(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(smb_limits, "CONNECT_TIMEOUT_S", LIMIT)
    monkeypatch.setattr(smb_limits, "REQUEST_TIMEOUT_S", LIMIT)


def _source(area: Area, relay: Relay) -> Source:
    return smb_support.smb_source(area.stand, area.name, port=relay.port)


def _two_addresses(area: Area, relay: Relay) -> Source:
    """``host`` is a name with two addresses; the relay listens on the first only."""
    source_id = uuid.uuid4()
    entry = {
        "sources": [str(source_id)],
        "host": "smb.share.test",
        "ports": [relay.port],
        "networks": ["127.0.0.0/8"],
    }
    answers = {"smb.share.test": ("127.0.0.1", "127.0.0.2")}
    base = _source(area, relay)
    return Source(
        source_id,
        "files",
        {**base.config, "host": "smb.share.test"},
        base.secrets,
        fetcher=replay_fetcher([], source_id=source_id, allow=[entry], answers=answers),
        known=support.new_view(source_id),
    )


def _silent_from(relay: Relay, position: int) -> None:
    """The server's frames from ``position`` on never arrive; the connection stays open."""
    relay.edit = lambda at, _frame: b"" if at >= position else None


def _pending_from(relay: Relay, position: int) -> None:
    """In place of the server's frame at ``position``: ``STATUS_PENDING`` for the request that is
    waiting, again and again, faster than the library's one second minimum wait."""

    def inject(at: int) -> bytes | None:
        if at != position:
            return None
        time.sleep(0.05)
        with relay.lock:
            if len(relay.client) <= position:
                return b""  # the request is not here yet
            request = relay.client[position]
        return framed(
            smb_frames.header(
                int.from_bytes(request[12:14], "little"),
                status=smb_limits.STATUS_PENDING,
                flags=smb_frames.SERVER_TO_REDIR | ASYNC,
                message_id=int.from_bytes(request[MESSAGE_ID], "little"),
                session_id=0,
            )
            + b"\x09\x00\x00\x00\x00\x00\x00\x00\x00"
        )

    relay.before_server = inject


async def _until(ready: Callable[[], bool]) -> None:
    with anyio.fail_after(HANG):
        while not ready():
            await asyncio.sleep(0.005)


async def _fails(call: Awaitable[object], error: type[Exception]) -> float:
    started = time.monotonic()
    with anyio.fail_after(HANG), pytest.raises(error) as raised:
        await call
    assert type(raised.value) is error
    return time.monotonic() - started


async def _opens(src: Source) -> None:
    async with open_backend(src):
        pass


# Session setup ------------------------------------------------------------------------------


@pytest.mark.usefixtures("short")
@pytest.mark.parametrize("position", SETUP, ids=SETUP_IDS)
async def test_a_silent_server_ends_the_connect(
    area: Area, relay: Relay, connects: Connects, position: int
) -> None:
    _silent_from(relay, position)
    took = await _fails(_opens(_source(area, relay)), RootUnavailable)
    assert connects.held() == []
    assert LIMIT <= took < LIMIT + SLACK
    assert len(relay.client) == position + 1  # nothing was sent after the unanswered request


@pytest.mark.usefixtures("short")
@pytest.mark.parametrize("position", SETUP[1:3], ids=SETUP_IDS[1:3])
async def test_a_pending_server_ends_the_connect(
    area: Area, relay: Relay, connects: Connects, position: int
) -> None:
    _pending_from(relay, position)
    took = await _fails(_opens(_source(area, relay)), RootUnavailable)
    assert connects.held() == []
    assert LIMIT <= took < LIMIT + SLACK


@pytest.mark.usefixtures("short")
async def test_the_limit_covers_session_setup_as_a_whole(
    area: Area, relay: Relay, connects: Connects
) -> None:
    """Each answer arrives within a request's limit, but not all of them within the setup's."""

    def slow(at: int, _frame: bytes) -> None:
        if at in (CHALLENGE_AT, FINAL_AT, TREE_AT):
            time.sleep(0.6 * LIMIT)

    relay.edit = slow
    took = await _fails(_opens(_source(area, relay)), RootUnavailable)
    assert connects.held() == []
    assert took < LIMIT + SLACK


@pytest.mark.usefixtures("short")
async def test_the_setup_limit_ends_with_the_setup(area: Area, relay: Relay) -> None:
    async with open_backend(_source(area, relay)) as backend:
        await asyncio.sleep(1.2 * LIMIT)
        assert await backend.list_directory(()) == ()


@pytest.mark.usefixtures("short")
async def test_the_next_address_is_tried_after_a_silent_one(
    area: Area, relay: Relay, connects: Connects
) -> None:
    _silent_from(relay, CHALLENGE_AT)
    await _fails(_opens(_two_addresses(area, relay)), RootUnavailable)
    assert connects.tried == [("127.0.0.1", relay.port), ("127.0.0.2", relay.port)]
    assert connects.held() == []


@pytest.mark.parametrize("native", [True, False], ids=["task", "scope"])
@pytest.mark.parametrize("mode", [_silent_from, _pending_from], ids=["silent", "pending"])
@pytest.mark.parametrize("position", SETUP[1:3], ids=SETUP_IDS[1:3])
async def test_a_cancelled_connect_is_over_when_it_returns(
    area: Area,
    relay: Relay,
    connects: Connects,
    position: int,
    mode: Callable[[Relay, int], None],
    native: bool,
) -> None:
    """With the real limits: the socket is closed, the library's thread and the connect have
    ended, and the second address is never tried."""
    mode(relay, position)
    src = _two_addresses(area, relay)
    started = 0.0

    async def cancel(stop: Callable[[], object]) -> None:
        nonlocal started
        await _until(lambda: len(relay.client) > position)
        started = time.monotonic()
        stop()

    if native:
        task = asyncio.create_task(_opens(src))
        await cancel(task.cancel)
        with anyio.fail_after(HANG), pytest.raises(asyncio.CancelledError):
            await task
    else:
        async with anyio.create_task_group() as group:
            group.start_soon(_opens, src)
            await cancel(group.cancel_scope.cancel)
    assert connects.held() == []
    assert time.monotonic() - started < 5
    await asyncio.sleep(0.2)
    assert connects.tried == [("127.0.0.1", relay.port)]


async def test_a_call_cancelled_while_the_socket_opens_sends_nothing(
    area: Area, relay: Relay, connects: Connects
) -> None:
    """The library holds the socket back until it is connected, so the call waits for that and
    then closes it."""
    entered, go_on = threading.Event(), threading.Event()

    def hold() -> None:
        entered.set()
        assert go_on.wait(HANG)

    connects.before = hold
    task = asyncio.create_task(_opens(_two_addresses(area, relay)))
    await _until(entered.is_set)
    task.cancel()
    await asyncio.sleep(0.1)
    assert not task.done()
    go_on.set()
    with anyio.fail_after(HANG), pytest.raises(asyncio.CancelledError):
        await task
    assert connects.held() == []
    assert connects.tried == [("127.0.0.1", relay.port)]
    await asyncio.sleep(0.1)
    assert relay.client == []


async def test_a_connect_that_ends_as_the_call_is_cancelled_is_released(
    area: Area, relay: Relay, connects: Connects, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.connectors.files import smb_transport

    entered, go_on = threading.Event(), threading.Event()
    connect, release = smb_backend._connect, smb_transport.Wire.release
    released: list[Any] = []

    def held(*args: Any) -> Any:
        backend = connect(*args)
        entered.set()
        assert go_on.wait(HANG)
        return backend

    def recorded(wire: Any) -> None:
        release(wire)
        released.append(wire)

    monkeypatch.setattr(smb_backend, "_connect", held)
    monkeypatch.setattr(smb_transport.Wire, "release", recorded)
    task = asyncio.create_task(_opens(_source(area, relay)))
    await _until(entered.is_set)
    task.cancel()
    await asyncio.sleep(0.05)
    go_on.set()
    with anyio.fail_after(HANG), pytest.raises(asyncio.CancelledError):
        await task
    assert len(released) == 1
    assert connects.held() == []


# Later requests -----------------------------------------------------------------------------


@pytest.mark.usefixtures("short")
async def test_a_silent_server_ends_a_request_and_the_release(
    area: Area, relay: Relay, connects: Connects
) -> None:
    started = 0.0

    async def lists() -> None:
        nonlocal started
        async with open_backend(_source(area, relay)) as backend:
            _silent_from(relay, 0)
            started = time.monotonic()
            await backend.list_directory(())

    await _fails(lists(), BackendFailure)
    assert connects.held() == []
    # One limit, not one more for each of TREE_DISCONNECT and LOGOFF.
    assert LIMIT <= time.monotonic() - started < LIMIT + SLACK


@pytest.mark.usefixtures("short")
async def test_a_pending_server_ends_a_request(
    area: Area, relay: Relay, connects: Connects, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answers are encrypted, so the pending ones are delivered as the library's receive
    thread would, in place of the server's."""
    from smbprotocol.header import SMB2HeaderResponse

    from brain.connectors.files import smb_transport

    pending = SMB2HeaderResponse()
    pending.unpack(
        smb_frames.header(smb_frames.CREATE, status=smb_limits.STATUS_PENDING) + b"\x09" + b"\0" * 8
    )
    original = smb_transport.GuardedConnection.send
    stop, delivered = threading.Event(), []

    def send(connection: Any, *args: Any, **kwargs: Any) -> Any:
        request = original(connection, *args, **kwargs)

        def deliver() -> None:
            while not stop.wait(0.05):
                with request.response_event_lock:
                    request.response = pending
                    request.response_event.set()
                delivered.append(1)

        if not threads:
            threads.append(threading.Thread(target=deliver, daemon=True))
            threads[0].start()
        return request

    threads: list[threading.Thread] = []

    async def lists() -> None:
        async with open_backend(_source(area, relay)) as backend:
            _silent_from(relay, 0)
            monkeypatch.setattr(smb_transport.GuardedConnection, "send", send)
            started = time.monotonic()
            try:
                await backend.list_directory(())
            finally:
                took.append(time.monotonic() - started)

    took: list[float] = []
    try:
        await _fails(lists(), BackendFailure)
    finally:
        stop.set()
        threads[0].join()
    assert connects.held() == []
    assert LIMIT <= took[0] < LIMIT + SLACK
    assert len(delivered) > 5


@pytest.mark.parametrize("native", [True, False], ids=["task", "scope"])
async def test_a_cancelled_request_is_over_when_it_returns(
    area: Area, relay: Relay, connects: Connects, native: bool
) -> None:
    """The step, the socket and the thread have ended when the backend call itself returns, not
    only when the backend is left."""
    async with open_backend(_source(area, relay)) as backend:
        _silent_from(relay, 0)
        sent = len(relay.client)
        if native:
            task = asyncio.create_task(backend.list_directory(()))
            await _until(lambda: len(relay.client) > sent)
            started = time.monotonic()
            task.cancel()
            with anyio.fail_after(HANG), pytest.raises(asyncio.CancelledError):
                await task
        else:
            async with anyio.create_task_group() as group:
                group.start_soon(backend.list_directory, ())
                await _until(lambda: len(relay.client) > sent)
                started = time.monotonic()
                group.cancel_scope.cancel()
        with pytest.raises(BackendFailure):  # the connection is over for good
            await backend.list_directory(())
    assert time.monotonic() - started < 5
    assert connects.held() == []


async def test_a_call_cancelled_between_requests_waits_for_nothing_from_the_server(
    area: Area, relay: Relay, connects: Connects
) -> None:
    ready = asyncio.Event()

    async def call() -> None:
        async with open_backend(_source(area, relay)):
            _silent_from(relay, 0)
            ready.set()
            await asyncio.sleep(HANG)

    task = asyncio.create_task(call())
    await asyncio.wait_for(ready.wait(), HANG)
    started = time.monotonic()
    task.cancel()
    with anyio.fail_after(HANG), pytest.raises(asyncio.CancelledError):
        await task
    assert connects.held() == []
    assert time.monotonic() - started < 5


async def test_a_release_cancelled_while_the_server_is_silent_is_over_when_it_returns(
    area: Area, relay: Relay, connects: Connects
) -> None:
    sent: list[int] = []

    async def call() -> None:
        async with open_backend(_source(area, relay)):
            _silent_from(relay, 0)
            sent.append(len(relay.client))

    task = asyncio.create_task(call())
    await _until(lambda: bool(sent) and len(relay.client) > sent[0])
    started = time.monotonic()
    task.cancel()
    with anyio.fail_after(HANG), pytest.raises(asyncio.CancelledError):
        await task
    assert connects.held() == []
    assert time.monotonic() - started < 5


# The wait itself ----------------------------------------------------------------------------


class _Thread:
    def __init__(self, alive: bool) -> None:
        self.alive = alive

    def is_alive(self) -> bool:
        return self.alive


class _Request:
    def __init__(self) -> None:
        self.response_event = threading.Event()


class _Waiting(smb_limits.BoundedReceive):
    transport = None

    def __init__(self, alive: bool) -> None:
        self._t_worker = _Thread(alive)


def test_a_wait_ends_when_the_receive_thread_has() -> None:
    """A request the ended thread never marked would otherwise wait for its whole limit."""
    started = time.monotonic()
    with pytest.raises(WireFailure):
        _Waiting(alive=False).final(_Request(), None)
    assert time.monotonic() - started < 5


@pytest.mark.usefixtures("short")
def test_a_wait_without_a_time_out_has_the_requests_limit() -> None:
    """The library's ``Session.connect`` gives none."""
    ended: list[type[BaseException]] = []

    def wait() -> None:
        try:
            _Waiting(alive=True).final(_Request(), None)
        except WireFailure as error:
            ended.append(type(error))

    waiting = threading.Thread(target=wait, daemon=True)
    waiting.start()
    waiting.join(HANG)
    assert ended == [WireFailure]


def test_the_limits_are_the_work_files() -> None:
    assert (smb_limits.CONNECT_TIMEOUT_S, smb_limits.REQUEST_TIMEOUT_S) == (10, 60)
