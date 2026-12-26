"""Raw connections to the port of the operator MCP server (M13-36). Synthetic data only."""

from __future__ import annotations

import contextlib
import json
import socket
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

import httpx

from tests.mcp.support import message, protocol_headers
from tests.worker.console_process import LIMIT, ConsoleProcess


def request(
    token: str,
    more: Sequence[tuple[str, str]] = (),
    pad: int = 0,
    method: str = "tools/call",
) -> tuple[bytes, bytes]:
    """The head and the body of a call of ``list_sources``, or of ``method`` without parameters; the
    body has at least ``pad`` bytes."""
    params: dict[str, Any] = (
        {"name": "list_sources", "arguments": {}} if method == "tools/call" else {}
    )
    body = json.dumps(message(method, params)).encode().ljust(pad)
    headers = [
        *protocol_headers(method, params.get("name")),
        ("Host", "127.0.0.1"),
        ("Authorization", f"Bearer {token}"),
        ("Content-Length", str(len(body))),
        *more,
    ]
    lines = "".join(f"{name}: {value}\r\n" for name, value in headers)
    return f"POST /mcp HTTP/1.1\r\n{lines}\r\n".encode(), body


def connect(port: int, small: bool = False) -> socket.socket:
    """An open connection. ``small``: its system keeps little of an answer that nobody reads."""
    made = socket.socket()
    if small:
        made.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1)
    made.settimeout(LIMIT)
    try:
        made.connect(("127.0.0.1", port))
    except BaseException:
        made.close()
        raise
    return made


@contextlib.contextmanager
def silent(port: int, count: int) -> Iterator[list[socket.socket]]:
    """``count`` connections that say nothing."""
    held: list[socket.socket] = []
    try:
        for _ in range(count):
            held.append(connect(port))
        yield held
    finally:
        for each in held:
            each.close()


def everything(client: socket.socket) -> bytes:
    """What comes until the server closes the connection; nothing after a reset."""
    found = b""
    with contextlib.suppress(ConnectionError):
        while more := client.recv(1 << 16):
            found += more
    return found


def refuses(port: int) -> bool:
    """Nobody listens at the port."""
    try:
        connect(port).close()
    except ConnectionRefusedError:
        return True
    except ConnectionError:
        return False
    return False


def open_files(process: ConsoleProcess) -> int:
    return len(list(Path(f"/proc/{process.child.pid}/fd").iterdir()))


def answered(call: Callable[[], httpx.Response]) -> int:
    """The status, or 0 when the connection was closed without an answer."""
    try:
        return call().status_code
    except httpx.TransportError:
        return 0


def call_tool(process: ConsoleProcess, token: str) -> httpx.Response:
    head = {**dict(protocol_headers("tools/call", "list_sources"))}
    params = {"name": "list_sources", "arguments": {}}
    head["Authorization"] = f"Bearer {token}"
    return process.mcp("POST", "/mcp", message("tools/call", params), headers=head)
