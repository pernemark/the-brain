"""The guarded transport without a server (``docs/work/M04-20.md`` criteria 16, 17 and 19;
decisions 16 to 18): the phase read per frame, the length cap before any buffer, the final setup
check over a stub connection, and the pin and placement of the guard."""

from __future__ import annotations

import importlib.metadata
import socket
import threading
import uuid
from collections.abc import Iterator
from dataclasses import dataclass

import pytest

from brain.connectors.files import smb_frame_policy as fp
from brain.connectors.files import smb_guard
from brain.connectors.files import smb_transport as transport
from tests.connectors.files import smb_frames as f


class RecordingTcp(transport.GuardedTcp):
    """Records every length the guard asks the socket for."""

    def __init__(self, server: str, port: int, timeout: int | None) -> None:
        super().__init__(server, port, timeout)
        self.asked: list[int] = []

    def _recv(self, length: int, timeout: float) -> tuple[bytes | None, float]:
        self.asked.append(length)
        result: tuple[bytes | None, float] = super()._recv(length, timeout)
        return result


@dataclass
class Pair:
    tcp: RecordingTcp
    peer: socket.socket


@pytest.fixture
def pair() -> Iterator[Pair]:
    listener = socket.create_server(("127.0.0.1", 0))
    try:
        tcp = RecordingTcp("127.0.0.1", listener.getsockname()[1], 5)
        tcp.connect()
        peer, _ = listener.accept()
    finally:
        listener.close()
    try:
        yield Pair(tcp, peer)
    finally:
        tcp.close()
        peer.close()


def _refusal(tcp: transport.GuardedTcp) -> str:
    with pytest.raises(smb_guard.GuardRefused) as raised:
        tcp.recv(5)
    return str(raised.value)


def test_the_phase_is_read_per_frame_not_when_recv_is_entered(pair: Pair) -> None:
    """``recv`` is entered in the setup phase and blocks; the switch to strict happens while it
    waits; the setup-shaped plaintext frame that then arrives is judged by the strict rules."""
    outcome: list[str] = []
    entered = threading.Event()

    def receive() -> None:
        entered.set()
        try:
            pair.tcp.recv(5)
        except smb_guard.GuardRefused as error:
            outcome.append(str(error))
        else:
            outcome.append("accepted")

    worker = threading.Thread(target=receive)
    worker.start()
    assert entered.wait(5)
    threading.Event().wait(0.2)  # recv is now waiting in select
    pair.tcp.switch_strict(f.SESSION)
    pair.peer.sendall(f.framed(f.session_setup_response(0)))
    worker.join(5)
    assert outcome == [fp.STRICT]


def test_a_setup_frame_is_accepted_and_kept_in_the_setup_phase(pair: Pair) -> None:
    pair.peer.sendall(f.framed(f.negotiate_response()))
    pair.peer.sendall(f.framed(f.session_setup_response(0, status=f.MORE_PROCESSING)))
    pair.peer.sendall(f.framed(f.session_setup_response(0)))
    assert pair.tcp.recv(5) == f.negotiate_response()
    assert pair.tcp.recv(5)
    assert pair.tcp.recv(5) == f.session_setup_response(0)
    assert pair.tcp.negotiate == f.negotiate_response()
    assert pair.tcp.kept == [f.session_setup_response(0)]
    pair.peer.sendall(f.framed(f.session_setup_response(0)))
    assert _refusal(pair.tcp) == fp.SECOND_SETUP


@pytest.mark.parametrize("after_success", [False, True])
def test_a_second_negotiate_response_is_refused_and_not_kept(
    pair: Pair, after_success: bool
) -> None:
    """A plaintext ``NEGOTIATE`` frame injected before the switch to strict is never delivered as
    the answer to ``TREE_CONNECT`` and does not replace the server's clock."""
    genuine = f.negotiate_response()
    pair.peer.sendall(f.framed(genuine))
    assert pair.tcp.recv(5) == genuine
    if after_success:
        pair.peer.sendall(f.framed(f.session_setup_response(0)))
        assert pair.tcp.recv(5)
    pair.peer.sendall(f.framed(f.negotiate_response(system_time=1)))
    assert _refusal(pair.tcp) == fp.SETUP
    assert pair.tcp.negotiate == genuine


@pytest.mark.parametrize(
    "frame",
    [f.transform(), f.header(f.TREE_CONNECT), f.header(f.CREATE)],
    ids=["transform", "tree connect", "create"],
)
def test_the_setup_phase_refuses_other_frames(pair: Pair, frame: bytes) -> None:
    pair.peer.sendall(f.framed(frame))
    assert _refusal(pair.tcp) == fp.SETUP


@pytest.mark.parametrize(
    "frame",
    [
        f.header(f.QUERY_DIRECTORY) + b"\x00" * 60,
        f.header(f.QUERY_DIRECTORY, flags=f.SERVER_TO_REDIR | f.SIGNED) + b"\x00" * 60,
        f.transform(session_id=1),
        f.transform(80, original=81),
        f.transform(protocol=f.COMPRESSED),
    ],
    ids=["plaintext", "signed plaintext", "other session", "size", "compressed"],
)
def test_the_strict_phase_refuses(pair: Pair, frame: bytes) -> None:
    pair.tcp.switch_strict(f.SESSION)
    pair.peer.sendall(f.framed(frame))
    assert _refusal(pair.tcp) == fp.STRICT


def test_the_strict_phase_passes_an_encrypted_frame(pair: Pair) -> None:
    pair.tcp.switch_strict(f.SESSION)
    pair.peer.sendall(f.framed(f.transform()))
    assert pair.tcp.recv(5) == f.transform()


@pytest.mark.parametrize(
    "header",
    [
        b"\x00" + (fp.FRAME_CAP + 1).to_bytes(3, "big"),
        b"\xff\xff\xff\xff",
        b"\x01\x00\x00\x40",
        b"\x00\x00\x00\x10",
    ],
    ids=["cap + 1", "2**32 - 1", "first byte not zero", "under a header"],
)
def test_a_refused_length_is_never_read(pair: Pair, header: bytes) -> None:
    pair.peer.sendall(header + b"\x00" * 64)
    assert _refusal(pair.tcp) == fp.LENGTH
    assert pair.tcp.asked == [4]
    assert all(length <= fp.FRAME_CAP for length in pair.tcp.asked)


def test_a_closed_socket_reads_as_end(pair: Pair) -> None:
    pair.peer.close()
    assert pair.tcp.recv(5) == b""


# --- check_final_setup over a stub connection (criterion 17's unit cases) ----------------------


class StubConnection:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.calls: list[tuple[int, bool]] = []

    def verify_signature(self, header: object, session_id: int, force: bool = False) -> None:
        self.calls.append((session_id, force))
        if not self.ok:
            raise ValueError("signature")


@dataclass
class StubSession:
    session_id: int = f.SESSION
    encrypt_data: bool = True
    decryption_key: bytes = b"k" * 16


SIGNED = f.SERVER_TO_REDIR | f.SIGNED


@pytest.mark.parametrize(
    ("kept", "connection", "session", "ok"),
    [
        ([f.session_setup_response(0, flags=SIGNED)], StubConnection(), StubSession(), True),
        ([f.session_setup_response(0x4, flags=SIGNED)], StubConnection(), StubSession(), True),
        (
            [f.session_setup_response(fp.IS_GUEST, flags=SIGNED)],
            StubConnection(),
            StubSession(),
            False,
        ),
        (
            [f.session_setup_response(fp.IS_NULL, flags=SIGNED)],
            StubConnection(),
            StubSession(),
            False,
        ),
        ([f.session_setup_response(3, flags=SIGNED)], StubConnection(), StubSession(), False),
        ([f.session_setup_response(0)], StubConnection(), StubSession(), False),
        ([f.session_setup_response(0, flags=SIGNED)], StubConnection(False), StubSession(), False),
        (
            [f.session_setup_response(0, flags=SIGNED)],
            StubConnection(),
            StubSession(encrypt_data=False),
            False,
        ),
        (
            [f.session_setup_response(0, flags=SIGNED)],
            StubConnection(),
            StubSession(decryption_key=b""),
            False,
        ),
        ([], StubConnection(), StubSession(), False),
        ([f.session_setup_response(0, flags=SIGNED)] * 2, StubConnection(), StubSession(), False),
    ],
    ids=[
        "signed, neither flag",
        "signed, encrypt-data flag",
        "guest",
        "null",
        "guest and null",
        "not signed",
        "bad signature",
        "not encrypting",
        "no decryption key",
        "no response kept",
        "two responses kept",
    ],
)
def test_check_final_setup(
    kept: list[bytes], connection: StubConnection, session: StubSession, ok: bool
) -> None:
    assert transport.check_final_setup(kept, connection, session) is ok


def test_the_signature_is_checked_with_force() -> None:
    connection = StubConnection()
    assert transport.check_final_setup(
        [f.session_setup_response(0, flags=SIGNED)], connection, StubSession()
    )
    assert connection.calls == [(f.SESSION, True)]


# --- pin and placement (criterion 19) ----------------------------------------------------------


def test_the_installed_versions_are_the_pinned_ones() -> None:
    assert importlib.metadata.version("smbprotocol") == transport.SMBPROTOCOL_VERSION == "1.17.0"
    assert importlib.metadata.version("pyspnego") == transport.PYSPNEGO_VERSION == "0.13.0"


def test_the_guard_patches_nothing() -> None:
    import smbprotocol.connection
    import smbprotocol.transport

    assert smbprotocol.connection.Tcp is smbprotocol.transport.Tcp
    assert not isinstance(smbprotocol.connection.Connection.__dict__.get("transport"), property)
    assert "transport" not in vars(smbprotocol.connection.Connection)
    assert smbprotocol.transport.Tcp.recv is not transport.GuardedTcp.recv


def test_only_the_library_tcp_is_accepted_and_it_is_wrapped() -> None:
    import smbprotocol.transport

    connection = transport.GuardedConnection(uuid.uuid4(), "127.0.0.1", 1, require_signing=True)
    assert connection.transport is None
    connection.transport = smbprotocol.transport.Tcp("127.0.0.1", 1, 5)
    assert type(connection.transport) is transport.GuardedTcp
    assert not connection.transport.connected
    for value in (
        object(),
        transport.GuardedTcp("127.0.0.1", 1, 5),
        RecordingTcp("127.0.0.1", 1, 5),
        "x",
    ):
        with pytest.raises(TypeError):
            connection.transport = value
    assert type(connection.transport) is transport.GuardedTcp
