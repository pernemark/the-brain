"""What a listener puts around an ASGI app, whatever its own checks are (``docs/work/M10-7.md``
decisions 2 and 3, ``docs/work/M13-27.md``): a body read up to a bound before the app is asked, and
given to it again; ``Cache-Control: no-store`` on every answer; and a refusal in place of the app's
answer, noted while the app served the request.

Which requests are refused, in what order and with what text is the listener's. Nothing is caught
or logged here.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Final

from starlette.types import Message, Receive, Scope, Send

_NO_STORE: Final = b"no-store"
_REFUSED: Final = "brain.core.asgi_edge.refused"


class TooLarge(Exception):
    """The body is over the bound. Fixed text."""


class Gone(Exception):
    """The client left before its body had come. Fixed text."""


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
    """Note that the request ``scope`` is answered with the refusal ``status``. It must be noted
    before the app sends its answer, in the scope that :func:`unless_refused` was given."""
    scope[_REFUSED] = status


def unless_refused(
    scope: Scope, send: Send, answer: Callable[[int, Send], Awaitable[None]]
) -> Send:
    """``send``, but when a refusal was noted (:func:`refuse_request`), ``answer`` sends it, given
    its status and ``send``, in place of the app's whole answer."""
    replaced = False

    async def send_or_refuse(message: Message) -> None:
        nonlocal replaced
        if message["type"] == "http.response.start" and _REFUSED in scope:
            replaced = True
            await answer(scope[_REFUSED], send)
        elif not replaced:
            await send(message)

    return send_or_refuse
