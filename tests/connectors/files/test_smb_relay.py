"""The receive guard and the final setup check on the wire (``docs/work/M04-20.md`` criteria 16,
17 and 18's wire case), through a loopback relay (``smb_relay``) in front of the stand-in.

Server frames arrive in this order: 0 the NEGOTIATE response, 1 the intermediate SESSION_SETUP
response (``STATUS_MORE_PROCESSING_REQUIRED``, the NTLM ``CHALLENGE``), 2 the final SESSION_SETUP
response, 3 the encrypted TREE_CONNECT response, then one encrypted response per backend request.
Forged frames carry the message and session ids the client used (recorded at ``send``). Every
injected name and byte is synthetic.
"""

from __future__ import annotations

import struct
import threading
from collections.abc import Callable, Iterator
from typing import Any

import anyio
import pytest

from brain.connectors.files import smb_frame_policy
from brain.connectors.files.backend import BackendFailure, open_backend
from brain.connectors.files.errors import RootUnavailable
from tests.connectors.files import smb_frames, smb_support
from tests.connectors.files.smb_relay import Relay, framed
from tests.connectors.files.smb_support import Area, Wires

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-SMB-RELAY"
NEGOTIATE_AT, CHALLENGE_AT, FINAL_AT, TREE_AT = 0, 1, 2, 3
GUID_OFFSET = 64 + 8  # ServerGuid in the NEGOTIATE response body
RESERVED_OFFSET = 32
FLAGS_OFFSET = 16
SIGNATURE_OFFSET = 48
SESSION_FLAGS_OFFSET = 64 + 2
TRANSFORM_SESSION_OFFSET = 44
TRANSFORM_SIZE_OFFSET = 36
NTLMSSP = b"NTLMSSP\x00"
LM_KEY = 0x0000_0080


class Sent:
    """The (command, message id, session id) of every request the client sent, in order."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from brain.connectors.files import smb_transport

        self.requests: list[tuple[int, int, int]] = []
        self._recorded = threading.Condition()
        original = smb_transport.GuardedConnection.send

        def send(connection: Any, message: Any, sid: Any = None, *args: Any, **kwargs: Any) -> Any:
            request = original(connection, message, sid, *args, **kwargs)
            entry = (
                int(message.COMMAND),
                int(request.message["message_id"].get_value()),
                int(sid or 0),
            )
            with self._recorded:
                self.requests.append(entry)
                self._recorded.notify_all()
            return request

        monkeypatch.setattr(smb_transport.GuardedConnection, "send", send)

    def first(self, command: int) -> tuple[int, int, int]:
        """The first ``command`` request. The request is on the wire before ``send`` returns and
        records it, so the relay's thread, with the server's answer in hand, waits for it."""

        def found() -> list[tuple[int, int, int]]:
            return [r for r in self.requests if r[0] == command]

        with self._recorded:
            assert self._recorded.wait_for(found, timeout=30), "the request was never sent"
            return found()[0]


class Lengths:
    """Every length the guard asks ``_recv`` for."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from brain.connectors.files import smb_transport

        self.asked: list[int] = []
        original = smb_transport.GuardedTcp._recv

        def recv(transport: Any, size: int, timeout: Any) -> Any:
            self.asked.append(size)
            return original(transport, size, timeout)

        monkeypatch.setattr(smb_transport.GuardedTcp, "_recv", recv)


@pytest.fixture(autouse=True)
def refusals(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The text of every refusal the guard raises, so a test shows that the guard refused the
    frame and not a later step of the library."""
    from brain.connectors.files import smb_transport

    raised: list[str] = []

    class Recorded(smb_transport.GuardRefused):
        def __init__(self, text: str) -> None:
            super().__init__(text)
            raised.append(text)

    monkeypatch.setattr(smb_transport, "GuardRefused", Recorded)
    return raised


@pytest.fixture
def area() -> Iterator[Area]:
    yield from smb_support.area_fixture()


@pytest.fixture
def relay(area: Area) -> Iterator[Relay]:
    with Relay(area.stand.host, area.stand.port) as running:
        yield running


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Sent:
    return Sent(monkeypatch)


@pytest.fixture
def wires(monkeypatch: pytest.MonkeyPatch) -> Wires:
    return smb_support.count_wires(monkeypatch)


def _source(area: Area, relay: Relay) -> Any:
    return smb_support.smb_source(area.stand, area.name, port=relay.port)


def _altered(frame: bytes, offset: int, value: bytes) -> bytes:
    return framed(frame[:offset] + value + frame[offset + len(value) :])


def _flipped(frame: bytes, offset: int) -> bytes:
    return _altered(frame, offset, bytes([frame[offset] ^ 0x01]))


def _at(position: int, change: Callable[[bytes], bytes]) -> Callable[[int, bytes], bytes | None]:
    def edit(at: int, frame: bytes) -> bytes | None:
        return change(frame) if at == position else None

    return edit


def _listing(message_id: int, session_id: int, *, signed: bool = False) -> bytes:
    """A plaintext QUERY_DIRECTORY response listing one canary-named file."""
    name = CANARY.encode("utf-16-le")
    entry = struct.pack(
        "<IIQQQQQQIIIBB24sHQ",
        0,
        0,
        *([132_000_000_000_000_000] * 4),
        9,
        9,
        0x80,
        len(name),
        0,
        0,
        0,
        b"\x00" * 24,
        0,
        777,
    )
    entry += name
    body = struct.pack("<HHI", 9, 72, len(entry)) + entry
    flags = smb_frames.SERVER_TO_REDIR | (smb_frames.SIGNED if signed else 0)
    head = bytearray(
        smb_frames.header(
            smb_frames.QUERY_DIRECTORY, flags=flags, message_id=message_id, session_id=session_id
        )
    )
    if signed:
        head[SIGNATURE_OFFSET:64] = b"\x5a" * 16
    return framed(bytes(head) + body)


async def _connect_fails(area: Area, relay: Relay) -> None:
    before = _handles(relay)
    with pytest.raises(RootUnavailable) as raised:
        async with open_backend(_source(area, relay)):
            pass
    assert type(raised.value) is RootUnavailable
    with anyio.fail_after(10):
        while _handles(relay) != before:
            await anyio.sleep(0.01)


def _handles(relay: Relay) -> int:
    return smb_support.handles() - relay.owned()


def _encrypted_sent(relay: Relay) -> int:
    return sum(1 for frame in relay.client if frame[:4] == smb_frames.TRANSFORM)


# Through the relay --------------------------------------------------------------------------


async def test_an_unchanged_relay_lists(area: Area, relay: Relay) -> None:
    smb_support.HostWriter(area.root).file("f", b"synthetic")
    async with open_backend(_source(area, relay)) as backend:
        assert {e.name for e in await backend.list_directory(())} == {"f"}
    assert len(relay.server) > TREE_AT


# Criterion 16: refused frames ---------------------------------------------------------------


async def _listing_refused(
    area: Area, relay: Relay, wires: Wires, forge: Callable[[bytes], bytes]
) -> None:
    """Arms ``forge`` for the response to the listing's QUERY_DIRECTORY."""
    smb_support.HostWriter(area.root).file("f", b"synthetic")
    marks: list[int] = []

    def arm(name: str, args: tuple[Any, ...]) -> None:
        if name == "query_directory" and not marks:
            marks.append(len(relay.server))
            relay.edit = _at(marks[0], forge)

    wires.hooks.append(arm)
    before = _handles(relay)
    async with open_backend(_source(area, relay)) as backend:
        with pytest.raises(BackendFailure) as raised:
            await backend.list_directory(())
        refused_after = len(relay.client)
    assert CANARY not in repr(raised.value)
    assert marks
    assert len(relay.client) == refused_after  # nothing was sent after the refused frame
    with anyio.fail_after(10):
        while _handles(relay) != before:
            await anyio.sleep(0.01)


async def test_a_plaintext_listing_is_refused(
    area: Area, relay: Relay, wires: Wires, sent: Sent, refusals: list[str]
) -> None:
    def forge(frame: bytes) -> bytes:
        _, message_id, session_id = sent.first(smb_frames.QUERY_DIRECTORY)
        return _listing(message_id, session_id)

    await _listing_refused(area, relay, wires, forge)
    assert refusals == [smb_frame_policy.STRICT]


async def test_a_signed_plaintext_listing_is_refused(
    area: Area, relay: Relay, wires: Wires, sent: Sent, refusals: list[str]
) -> None:
    def forge(frame: bytes) -> bytes:
        _, message_id, session_id = sent.first(smb_frames.QUERY_DIRECTORY)
        return _listing(message_id, session_id, signed=True)

    await _listing_refused(area, relay, wires, forge)
    assert refusals == [smb_frame_policy.STRICT]


@pytest.mark.parametrize(
    ("change", "refusal"),
    [
        (lambda frame: _flipped(frame, 100), None),  # one ciphertext byte: the AEAD refuses it
        (lambda frame: _flipped(frame, TRANSFORM_SESSION_OFFSET), smb_frame_policy.STRICT),
        (lambda frame: _flipped(frame, TRANSFORM_SIZE_OFFSET), smb_frame_policy.STRICT),
        (lambda frame: framed(smb_frames.COMPRESSED + frame[4:]), smb_frame_policy.STRICT),
        (lambda frame: b"\x01" + framed(frame)[1:], smb_frame_policy.LENGTH),
    ],
    ids=["ciphertext", "session id", "original size", "compressed", "length byte"],
)
async def test_an_altered_encrypted_listing_is_refused(
    area: Area,
    relay: Relay,
    wires: Wires,
    change: Callable[[bytes], bytes],
    refusal: str | None,
    refusals: list[str],
) -> None:
    await _listing_refused(area, relay, wires, change)
    assert refusals == ([] if refusal is None else [refusal])


@pytest.mark.parametrize("length", [smb_frame_policy.FRAME_CAP + 1, 2**32 - 1])
async def test_an_oversized_length_is_never_read(
    area: Area,
    relay: Relay,
    wires: Wires,
    monkeypatch: pytest.MonkeyPatch,
    length: int,
    refusals: list[str],
) -> None:
    lengths = Lengths(monkeypatch)
    await _listing_refused(area, relay, wires, lambda frame: length.to_bytes(4, "big"))
    assert refusals == [smb_frame_policy.LENGTH]
    assert max(lengths.asked) <= smb_frame_policy.FRAME_CAP


async def test_a_plaintext_tree_connect_answer_is_refused(
    area: Area, relay: Relay, sent: Sent, refusals: list[str]
) -> None:
    def forge(frame: bytes) -> bytes:
        _, message_id, session_id = sent.first(smb_frames.TREE_CONNECT)
        body = struct.pack("<HBBIII", 16, 1, 0, 0, 0, 0x001F01FF)
        return framed(
            smb_frames.header(smb_frames.TREE_CONNECT, message_id=message_id, session_id=session_id)
            + body
        )

    relay.edit = _at(TREE_AT, forge)
    await _connect_fails(area, relay)
    assert refusals == [smb_frame_policy.STRICT]


@pytest.mark.parametrize(
    "change",
    [
        lambda frame: _altered(frame, 12, struct.pack("<H", smb_frames.TREE_CONNECT)),
        lambda frame: framed(smb_frames.transform(len(frame))),
    ],
    ids=["another command", "transform frame"],
)
async def test_a_setup_frame_out_of_place_is_refused(
    area: Area, relay: Relay, change: Callable[[bytes], bytes], refusals: list[str]
) -> None:
    relay.edit = _at(CHALLENGE_AT, change)
    await _connect_fails(area, relay)
    assert refusals == [smb_frame_policy.SETUP]
    assert _encrypted_sent(relay) == 0


async def test_the_switch_race_is_refused(
    area: Area, relay: Relay, sent: Sent, refusals: list[str]
) -> None:
    """A plaintext SESSION_SETUP-shaped frame with the TREE_CONNECT's message id, injected right
    after TREE_CONNECT is sent and ahead of the server's encrypted answer."""
    injected: list[bool] = []

    def inject(position: int) -> bytes | None:
        if position != TREE_AT or injected:
            return None
        _, message_id, session_id = sent.first(smb_frames.TREE_CONNECT)
        injected.append(True)
        return framed(
            smb_frames.header(
                smb_frames.SESSION_SETUP, message_id=message_id, session_id=session_id
            )
            + struct.pack("<HHHH", 9, 0, 72, 0)
        )

    relay.before_server = inject
    await _connect_fails(area, relay)
    assert injected
    assert refusals == [smb_frame_policy.STRICT]


# Criterion 17: the final setup response and the pre-authentication binding ------------------


def _target_info_byte(frame: bytes) -> int:
    """The offset in ``frame`` of the first byte of the CHALLENGE's target information."""
    start = frame.index(NTLMSSP)
    length, _, offset = struct.unpack_from("<HHI", frame, start + 40)
    assert length > 4
    return start + int(offset) + 4  # inside the first AV pair's value


@pytest.mark.parametrize(
    ("position", "change"),
    [
        (FINAL_AT, lambda frame: _flipped(frame, SIGNATURE_OFFSET + 3)),
        (
            FINAL_AT,
            lambda frame: _altered(
                frame,
                FLAGS_OFFSET,
                struct.pack(
                    "<I", struct.unpack_from("<I", frame, FLAGS_OFFSET)[0] & ~smb_frames.SIGNED
                ),
            ),
        ),
        (
            FINAL_AT,
            lambda frame: _altered(
                frame,
                SESSION_FLAGS_OFFSET,
                struct.pack("<H", struct.unpack_from("<H", frame, SESSION_FLAGS_OFFSET)[0] | 1),
            ),
        ),
        (NEGOTIATE_AT, lambda frame: _flipped(frame, GUID_OFFSET + 5)),
        (CHALLENGE_AT, lambda frame: _flipped(frame, RESERVED_OFFSET)),
        (CHALLENGE_AT, lambda frame: _flipped(frame, _target_info_byte(frame))),
    ],
    ids=[
        "signature byte",
        "signed flag cleared",
        "guest flag",
        "negotiate server guid",
        "setup header reserved",
        "challenge target info",
    ],
)
async def test_an_altered_setup_fails_before_tree_connect(
    area: Area, relay: Relay, position: int, change: Callable[[bytes], bytes]
) -> None:
    relay.edit = _at(position, change)
    await _connect_fails(area, relay)
    assert _encrypted_sent(relay) == 0  # no TREE_CONNECT was sent


# Criterion 18: NTLMv2 on the wire -----------------------------------------------------------


async def test_the_authenticate_message_is_ntlmv2_without_an_lm_key(
    area: Area, relay: Relay
) -> None:
    async with open_backend(_source(area, relay)) as backend:
        await backend.list_directory(())
    authenticate = [
        frame[frame.index(NTLMSSP) :]
        for frame in relay.client
        if NTLMSSP + b"\x03\x00\x00\x00" in frame
    ]
    assert len(authenticate) == 1
    message = authenticate[0]
    nt_length = struct.unpack_from("<H", message, 20)[0]
    flags = struct.unpack_from("<I", message, 60)[0]
    assert nt_length > 24
    assert not flags & LM_KEY
