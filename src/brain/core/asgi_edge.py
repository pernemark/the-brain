"""What a listener puts around an ASGI app, whatever its own checks are (``docs/work/M10-7.md``
decisions 2 and 3, ``docs/work/M13-27.md``): a body read up to a bound before the app is asked, and
given to it again; a bound for what a body holds beside the arguments of a tool
(``docs/work/M13-34.md`` decision 4); ``Cache-Control: no-store`` on every answer; and a refusal in
place of the app's answer, noted while the app served the request.

Which requests are refused, in what order and with what text is the listener's. Nothing of the
app is caught, and nothing is logged here.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Final

import pydantic_core
from starlette.types import Message, Receive, Scope, Send

_NO_STORE: Final = b"no-store"
_REFUSED: Final = "brain.core.asgi_edge.refused"


class TooLarge(Exception):
    """The body, or what it holds beside the arguments of a tool, is over the bound. Fixed text."""


class Gone(Exception):
    """The client left before the app was asked: nobody reads an answer. Fixed text."""


class RefusalLost(Exception):
    """A refusal was noted where nobody would send it. Fixed text."""


async def read_body(receive: Receive, bound: int) -> bytes:
    """The whole body, of at most ``bound`` bytes; past the bound nothing more is read. Else
    :class:`TooLarge`, or :class:`Gone`."""
    held = bytearray()
    while True:
        message = await receive()
        if message["type"] != "http.request":
            raise Gone
        held.extend(message.get("body", b""))
        if len(held) > bound:
            raise TooLarge
        if not message.get("more_body", False):
            return bytes(held)


def check_envelope(body: bytes, bound: int) -> None:
    """:class:`TooLarge` when what ``body``, a request to an MCP server, holds beside the arguments
    of a tool (``params.arguments``) is more than ``bound`` bytes.

    The SDK walks that part over and over, and the arguments hardly at all. Counted is the part
    written as compact JSON in UTF-8, not as it came: a client may write each letter of its
    arguments as ``\\uXXXX``. ``body`` is parsed as the SDK does it, so both see the same one of two
    equal keys. What is no JSON object is left to the SDK, which refuses it."""
    if len(body) <= bound:
        return
    try:
        message: Any = pydantic_core.from_json(body)
    except ValueError:
        return
    if not isinstance(message, dict):
        return
    params = message.get("params")
    if isinstance(params, dict):
        params.pop("arguments", None)
    if len(pydantic_core.to_json(message)) > bound:
        raise TooLarge


def read_already(body: bytes, receive: Receive) -> Receive:
    """``receive`` with ``body`` first; after it, what the client does (it can leave)."""
    pending = [body]

    async def replay() -> Message:
        if pending:
            return {"type": "http.request", "body": pending.pop(), "more_body": False}
        return await receive()

    return replay


def no_store(send: Send) -> Send:
    """``send``, but the answer has ``Cache-Control: no-store`` exactly once."""

    async def send_no_store(message: Message) -> None:
        if message["type"] == "http.response.start":
            sent = message.get("headers", ())
            kept = [pair for pair in sent if pair[0].lower() != b"cache-control"]
            message = {**message, "headers": [*kept, (b"cache-control", _NO_STORE)]}
        await send(message)

    return send_no_store


def refuse_request(scope: Scope, status: int) -> None:
    """Note that the request ``scope`` is answered with the refusal ``status``.

    :class:`RefusalLost` when the app's own answer would go out all the same: ``scope`` is not the
    one that :func:`unless_refused` was given, but a copy or another; or the answer has started.
    Whoever notes a refusal gives an answer that holds nothing of the request then too."""
    note = scope.get(_REFUSED)
    if note is None:
        raise RefusalLost
    note(scope, status)


def unless_refused(
    scope: Scope, send: Send, answer: Callable[[int, Send], Awaitable[None]]
) -> Send:
    """``send``, but when a refusal was noted (:func:`refuse_request`), ``answer`` sends it, given
    its status and ``send``, in place of the app's whole answer. It writes its key into ``scope``,
    which must be the one that the app is given."""
    own = id(scope)  # not the scope itself, which holds ``note``: no cycle keeps a request alive
    refused: int | None = None
    started = False

    def note(given: Scope, status: int) -> None:
        nonlocal refused
        if id(given) != own or started:
            raise RefusalLost
        refused = status

    async def send_or_refuse(message: Message) -> None:
        nonlocal started
        if message["type"] == "http.response.start":
            started = True
            if refused is not None:
                await answer(refused, send)
        if refused is None:
            await send(message)

    scope[_REFUSED] = note
    return send_or_refuse
