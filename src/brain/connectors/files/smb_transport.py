"""The only module that imports ``smbprotocol`` and ``spnego`` (``docs/work/M04-20.md``
decisions 4, 5, 6 and 16 to 20).

Nothing imports this module at module level: ``smb_backend`` imports it inside its connect path,
after ``smb_env_policy`` has passed (decision 19's import order).

- :class:`GuardedConnection` is the library's ``Connection`` with a ``transport`` property that
  turns the ``Tcp`` the library builds in ``connect`` into a :class:`GuardedTcp`, before any socket
  is opened; anything else assigned raises. No library global or class is patched.
- :class:`GuardedTcp` is the library's ``Tcp`` behind ``smb_guard.FrameGuard``.
- Both are bounded in time and can be ended from another thread (``smb_limits``).
- :func:`check_final_setup` is decision 18's step 3.
- :class:`Wire` sends the backend's requests. Every response is received with
  ``resolve_symlinks=False`` and the request time-out, so the library never re-sends a CREATE for
  a path the server named; a CREATE is built with ``Open.create(..., send=False)`` and never
  received through ``Open``. A response with a status raises :class:`WireStatus` (the status
  only); anything else raises :class:`WireFailure`. Neither keeps a library exception, so no
  name, token or frame byte travels with them.
"""

from __future__ import annotations

import uuid
from typing import Any

from smbprotocol.connection import Connection, Dialects
from smbprotocol.exceptions import SMBResponseException
from smbprotocol.header import SMB2HeaderResponse
from smbprotocol.open import (
    ImpersonationLevel,
    Open,
    SMB2CloseRequest,
    SMB2QueryDirectoryRequest,
    SMB2ReadRequest,
)
from smbprotocol.session import Session, SMB2Logoff
from smbprotocol.transport import Tcp
from smbprotocol.tree import SMB2TreeConnectRequest, SMB2TreeDisconnect, TreeConnect

from brain.connectors.files import smb_frame_policy as frames
from brain.connectors.files import smb_guard, smb_limits, smb_opening
from brain.connectors.files import smb_info_calc as info
from brain.connectors.files.smb_wire import QueryInfoRequest, WireFailure, WireStatus

SMBPROTOCOL_VERSION = "1.17.0"
PYSPNEGO_VERSION = "0.13.0"
DIALECT_3_1_1 = 0x0311
SHARE_ALL = 0x7  # FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE
FILE_OPEN = 1
NO_MORE_FILES = 0x8000_0006
NO_SUCH_FILE = 0xC000_000F  # the first page of a pattern nothing matches
ID_BOTH_DIRECTORY = 37
RESTART_SCANS = 0x01


class GuardedTcp(smb_guard.FrameGuard, smb_limits.EndableSocket, Tcp):  # type: ignore[misc]
    def __init__(self, server: str, port: int, timeout: int | None) -> None:
        Tcp.__init__(self, server, port, timeout)
        smb_guard.FrameGuard.__init__(self)
        smb_limits.EndableSocket.__init__(self)

    def connect(self) -> None:
        if not self.aborted:
            super().connect()
        if self.aborted:  # before, or while the socket was being opened
            self.close()
            raise WireFailure

    def close(self) -> None:
        self.abort()
        with self._ending:
            super().close()


class GuardedConnection(Connection, smb_limits.BoundedReceive):  # type: ignore[misc]
    @property
    def transport(self) -> GuardedTcp | None:
        guarded: GuardedTcp | None = self.__dict__.get("_guarded")
        return guarded

    @transport.setter
    def transport(self, value: Any) -> None:
        if value is None:
            self.__dict__["_guarded"] = None
        elif type(value) is Tcp:
            guarded = GuardedTcp(value.server, value.port, value.timeout)
            self.__dict__["_guarded"] = guarded
            if self._aborted:
                guarded.abort()
        else:
            raise TypeError("only the library's own Tcp transport is accepted")

    def receive(
        self,
        request: Any,
        wait: bool = True,
        timeout: float | None = None,
        resolve_symlinks: bool = False,
    ) -> Any:
        """In place of the library's (``smb_limits``); a symbolic link is never followed."""
        response = self.final(request, timeout)
        if response["status"].get_value() == 0x8000002D:
            self.outstanding_requests[request.message["message_id"].get_value()] = request
            return super().receive(request, timeout=5)
        if response["status"].get_value() != frames.STATUS_SUCCESS:
            raise SMBResponseException(response)
        return response

    def release(self) -> None:
        """Close the socket and wait for the receive thread to end."""
        transport = self.transport
        if transport is not None:
            transport.close()
        self.join()


def check_final_setup(kept: list[bytes], connection: Any, session: Any) -> bool:
    """Decision 18, step 3: the one kept final ``SESSION_SETUP`` response is signed with the
    session's key, is neither guest nor null, and the session encrypts."""
    if len(kept) != 1 or not frames.flags(kept[0]) & frames.SIGNED:
        return False
    header = SMB2HeaderResponse()
    header.unpack(kept[0])
    try:
        connection.verify_signature(header, session.session_id, force=True)
    except Exception:  # any failure of the check is a refusal
        return False
    if not frames.session_flags_ok(frames.session_flags(kept[0])):
        return False
    return bool(session.encrypt_data) and bool(session.decryption_key)


class Wire:  # smb_wire.Connected
    """One connection, session and tree; every method blocks the calling thread."""

    def __init__(self, connection: GuardedConnection, session: Any, tree: Any) -> None:
        self._connection = connection
        self._session = session
        self._tree = tree

    @property
    def max_read_size(self) -> int:
        return int(self._connection.max_read_size)

    def _exchange(self, message: Any, outputs: int, tree: bool = True) -> bytes:
        if not frames.plan_ok([outputs]):
            raise WireFailure
        status: int | None = None
        body: bytes | None = None
        try:
            tid = self._tree.tree_connect_id if tree else None
            request = self._connection.send(message, sid=self._session.session_id, tid=tid)
            response = self._connection.receive(
                request, timeout=smb_limits.REQUEST_TIMEOUT_S, resolve_symlinks=False
            )
            body = bytes(response["data"].get_value())
        except SMBResponseException as error:
            status = int(error.status)
        except Exception:  # every other failure is one fixed failure
            status = None
        if body is not None:
            return body
        if status is not None:
            raise WireStatus(status)
        raise WireFailure

    def create(self, path: str, access: int, options: int) -> info.Created:
        opening = Open(self._tree, path)
        message = opening.create(
            ImpersonationLevel.Impersonation, access, 0, SHARE_ALL, FILE_OPEN, options, send=False
        )[0]
        created = info.created(self._exchange(message, 1024))
        if created is None:
            raise WireFailure
        return created

    def query_info(
        self, file_id: bytes, kind: int, klass: int, limit: int, extra: int = 0
    ) -> bytes:
        body = self._exchange(QueryInfoRequest(file_id, kind, klass, limit, extra), limit)
        buffer = info.output(body, limit)
        if buffer is None:
            raise WireFailure
        return buffer

    def query_directory(
        self, file_id: bytes, pattern: str, first: bool, limit: int
    ) -> bytes | None:
        message = SMB2QueryDirectoryRequest()
        message["file_information_class"] = ID_BOTH_DIRECTORY
        message["flags"] = RESTART_SCANS if first else 0
        message["output_buffer_length"] = limit
        message["file_id"] = file_id
        message["buffer"] = pattern.encode("utf-16-le", "surrogatepass")
        try:
            body = self._exchange(message, limit)
        except WireStatus as error:
            if error.status in (NO_MORE_FILES, NO_SUCH_FILE):
                return None
            raise
        buffer = info.output(body, limit)
        if buffer is None:
            raise WireFailure
        return buffer

    def read(self, file_id: bytes, offset: int, length: int) -> bytes:
        message = SMB2ReadRequest()
        message["length"] = length
        message["offset"] = offset
        message["file_id"] = file_id
        message["padding"] = 0x50
        data = info.read_data(self._exchange(message, length), length)
        if data is None:
            raise WireFailure
        return data

    def close(self, file_id: bytes) -> None:
        message = SMB2CloseRequest()
        message["file_id"] = file_id
        self._exchange(message, 1024)

    def abort(self) -> None:
        self._connection.abort()

    def release(self) -> None:
        """Disconnect the tree, log off and close the connection; never raises."""
        for message, tree in ((SMB2TreeDisconnect(), True), (SMB2Logoff(), False)):
            try:
                self._exchange(message, 1024, tree)
            except (WireStatus, WireFailure):
                break
        self._connection.release()


def connect(
    opening: smb_opening.Opening,
    address: str,
    port: int,
    share: str,
    user: str,
    password: str,
    domain: str | None,
) -> tuple[Wire, int] | None:
    """Decision 18's steps on a new connection to ``address`` (a literal); the wire and the
    negotiate response's ``SystemTime``, or ``None`` (every connection released)."""
    connection = GuardedConnection(uuid.uuid4(), address, port, require_signing=True)
    opening.attach(connection)
    wire: Wire | None = None
    try:
        wire = _establish(connection, share, user, password, domain)
    except Exception:  # any failure of the steps: "root unavailable"
        wire = None
    transport = connection.transport
    system_time = None if transport is None else transport.negotiate
    if wire is None or system_time is None:
        connection.release()
        return None
    time = frames.negotiate_time(system_time)
    if time is None:
        wire.release()
        return None
    return wire, time


def _establish(
    connection: GuardedConnection, share: str, user: str, password: str, domain: str | None
) -> Wire | None:
    connection.limit(smb_limits.CONNECT_TIMEOUT_S)
    connection.connect(dialect=Dialects.SMB_3_1_1, timeout=smb_limits.CONNECT_TIMEOUT_S)
    if connection.dialect != DIALECT_3_1_1 or not connection.supports_encryption:
        return None
    if not connection.cipher_id:
        return None
    username = user if domain is None else f"{domain}\\{user}"
    session = Session(connection, username, password, require_encryption=True, auth_protocol="ntlm")
    connection.limit(smb_limits.REQUEST_TIMEOUT_S)
    session.connect()
    transport = connection.transport
    if transport is None or not check_final_setup(transport.kept, connection, session):
        return None
    transport.switch_strict(int(session.session_id))
    tree = TreeConnect(session, f"\\\\{connection.server_name}\\{share}")
    wire = Wire(connection, session, tree)
    request = SMB2TreeConnectRequest()
    request["buffer"] = tree.share_name.encode("utf-16-le")
    sent = connection.send(request, sid=session.session_id)
    header = connection.receive(sent, timeout=smb_limits.REQUEST_TIMEOUT_S, resolve_symlinks=False)
    connection.limit(None)
    tree.tree_connect_id = header["tree_id"].get_value()
    tree.encrypt_data = True
    tree.is_dfs_share = False
    session.tree_connect_table[tree.tree_connect_id] = tree
    return wire
