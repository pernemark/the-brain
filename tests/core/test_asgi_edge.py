"""What a listener puts around an app, with small apps and by ASGI messages alone
(``docs/work/M13-27.md`` criteria 2 and 3; ``docs/work/M13-15.md`` decision 5), and what both
``asgi_*`` modules may hold (M13-27 decision 3); and the bound of what is not the arguments of a
tool (``docs/work/M13-34.md`` criterion 4). Synthetic data only."""

from __future__ import annotations

import ast
import gc
import inspect
import json
import weakref
from typing import Any

import pytest
from starlette.types import Message, Receive, Scope, Send

from brain.core import asgi_call, asgi_edge
from brain.core.asgi_edge import (
    Gone,
    RefusalLost,
    TooLarge,
    check_envelope,
    no_store,
    read_already,
    read_body,
    refuse_request,
    unless_refused,
)
from tests.api.test_api_rules import storage

pytestmark = pytest.mark.anyio

BOUND = 10
GONE: Message = {"type": "http.disconnect"}


def part(body: bytes, more: bool = False) -> Message:
    return {"type": "http.request", "body": body, "more_body": more}


def receiving(left: list[Message]) -> Receive:
    """A client that sends ``left``; what is still there afterwards was not asked for."""

    async def receive() -> Message:
        return left.pop(0)

    return receive


def noting(sent: list[Message]) -> Send:
    async def send(message: Message) -> None:
        sent.append(message)

    return send


# --- the body -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "parts",
    [
        [part(b"")],
        [{"type": "http.request"}],
        [part(b"x" * BOUND)],
        [part(b"x" * 4, True), part(b"y" * 6)],
        [part(b"x" * BOUND, True), part(b"")],
        [part(b"", True), {"type": "http.request", "more_body": True}, part(b"x")],
    ],
    ids=["empty", "bare", "bound", "bound in parts", "bound and an empty end", "empty parts"],
)
async def test_a_body_up_to_the_bound_is_whole(parts: list[Message]) -> None:
    whole = b"".join(message.get("body", b"") for message in parts)
    left = [*parts, GONE]
    assert await read_body(receiving(left), BOUND) == whole
    assert left == [GONE]


@pytest.mark.parametrize(
    "parts",
    [
        [part(b"x" * (BOUND + 1))],
        [part(b"x" * (BOUND + 1), True)],
        [part(b"x" * BOUND, True), part(b"x")],
        [part(b"x" * BOUND, True), part(b"x", True)],
    ],
    ids=["one part", "one part of more", "in parts", "in parts of more"],
)
async def test_one_byte_more_is_too_large_and_nothing_more_is_read(parts: list[Message]) -> None:
    after = part(b"never read")
    left = [*parts, after]
    with pytest.raises(TooLarge) as told:
        await read_body(receiving(left), BOUND)
    assert left == [after]
    assert str(told.value) == ""


@pytest.mark.parametrize("before", [[], [part(b"{}", True)]], ids=["at once", "in its body"])
async def test_a_client_that_leaves_has_sent_no_body(before: list[Message]) -> None:
    """What had come is not taken for the whole body."""
    with pytest.raises(Gone) as told:
        await read_body(receiving([*before, GONE]), BOUND)
    assert str(told.value) == ""


async def test_the_body_is_given_once_and_then_what_the_client_does() -> None:
    for body in (b"body", b""):
        left = [GONE]
        receive = read_already(body, receiving(left))
        assert await receive() == part(body)
        assert left == [GONE]
        assert await receive() == GONE
        assert left == []


# --- the answer -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "others"),
    [
        ([], []),
        ([(b"a", b"b"), (b"a", b"c")], [(b"a", b"b"), (b"a", b"c")]),
        ([(b"cache-control", b"no-store")], []),
        (
            [(b"Cache-Control", b"public"), (b"a", b"b"), (b"CACHE-CONTROL", b"max-age=60")],
            [(b"a", b"b")],
        ),
    ],
    ids=["none", "others", "the same", "two others"],
)
async def test_an_answer_is_never_stored(
    given: list[tuple[bytes, bytes]], others: list[tuple[bytes, bytes]]
) -> None:
    sent: list[Message] = []
    send = no_store(noting(sent))
    start = {"type": "http.response.start", "status": 201, "headers": given, "trailers": False}
    body = {"type": "http.response.body", "body": b"cache-control: public"}
    before = list(given)
    await send(start)
    await send(body)
    assert sent == [{**start, "headers": [*others, (b"cache-control", b"no-store")]}, body]
    assert given == before  # the app's own list


async def test_an_answer_that_names_no_headers_is_never_stored_either() -> None:
    sent: list[Message] = []
    await no_store(noting(sent))({"type": "http.response.start", "status": 204})
    assert sent[0]["headers"] == [(b"cache-control", b"no-store")]


OWN: list[Message] = [
    {"type": "http.response.start", "status": 200, "headers": [(b"x", b"y")]},
    {"type": "http.response.body", "body": b"LEAK-", "more_body": True},
    {"type": "http.response.body", "body": b"CANARY"},
]


async def serve(scope: Scope, note: int | None) -> list[Message]:
    """What the client gets of :data:`OWN` when the app has noted ``note`` in its scope."""
    sent: list[Message] = []

    async def answer(status: int, send: Send) -> None:
        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": b"refused"})

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if note is not None:
            refuse_request(scope, note)
        for message in OWN:
            await send(message)

    await app(scope, receiving([]), unless_refused(scope, noting(sent), answer))
    return sent


@pytest.mark.parametrize("status", [401, 403])
async def test_a_noted_refusal_is_the_whole_answer(status: int) -> None:
    """Once, with the status that was noted, and nothing of the app's own answer after it."""
    assert await serve({"type": "http"}, status) == [
        {"type": "http.response.start", "status": status, "headers": []},
        {"type": "http.response.body", "body": b"refused"},
    ]


async def test_without_one_the_answer_is_the_apps() -> None:
    """Also when another request was refused, and whatever the client's headers are."""
    await serve({"type": "http"}, 401)
    key = asgi_edge._REFUSED.encode()
    for headers in ([], [(key, b"401")]):
        assert await serve({"type": "http", "headers": headers, "query_string": key}, None) == OWN


async def never(status: int, send: Send) -> None:
    raise AssertionError("no refusal is sent")


async def test_a_refusal_that_nobody_would_send_raises() -> None:
    """In a scope that was never wrapped, in a copy, and after the answer has started. The app's
    own answer goes out, so the app must know (M13-15 decision 5)."""
    with pytest.raises(RefusalLost) as told:
        refuse_request({"type": "http"}, 401)
    assert str(told.value) == ""

    scope: Scope = {"type": "http"}
    sent: list[Message] = []
    send = unless_refused(scope, noting(sent), never)
    with pytest.raises(RefusalLost):
        refuse_request(dict(scope), 401)
    await send(OWN[0])
    with pytest.raises(RefusalLost):
        refuse_request(scope, 403)
    for message in OWN[1:]:
        await send(message)
    assert sent == OWN


async def test_the_scope_of_one_request_is_not_kept_by_its_note() -> None:
    """No cycle: what a request held is given back when it ends, without the collector."""

    class Held(dict[str, object]):
        pass

    scope = Held(type="http")
    unless_refused(scope, noting([]), never)
    gone = weakref.ref(scope)
    gc.disable()
    try:
        del scope
        assert gone() is None
    finally:
        gc.enable()


# --- what is not the arguments of a tool ----------------------------------------------------------

ENVELOPE = 300


def compact(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def call(arguments: Any = None, **params: Any) -> dict[str, Any]:
    given = {} if arguments is None else {"arguments": arguments}
    return {"jsonrpc": "2.0", "id": "", "params": {"name": "x", **params, **given}}


def in_meta(text: str) -> bytes:
    return compact(call({"a": "y" * 1000}, _meta={"capabilities": [[text]]}))


def in_the_id(text: str) -> bytes:
    return compact({**call({"a": "y" * 1000}), "id": text})


def in_an_unknown_key(text: str) -> bytes:
    return compact({**call({"a": "y" * 1000}), "arguments": [text]})


def in_a_second_params(text: str) -> bytes:
    """The parser takes the last of two equal keys, and so does the SDK."""
    first = compact(call({"a": "y" * 1000}))
    return first[:-1] + b',"params":' + compact({"_meta": text}) + b"}"


def where_no_params_are(text: str) -> bytes:
    return compact({"jsonrpc": "2.0", "params": [{"arguments": text}]})


@pytest.mark.parametrize(
    "body", [in_meta, in_the_id, in_an_unknown_key, in_a_second_params, where_no_params_are]
)
def test_the_envelope_has_a_bound_and_the_arguments_have_none_here(body: Any) -> None:
    """To the byte: what is left without ``params.arguments`` is counted here by hand."""
    message = json.loads(body(""))
    if isinstance(message["params"], dict):
        message["params"].pop("arguments", None)
    room = ENVELOPE - len(compact(message))
    check_envelope(body("x" * room), ENVELOPE)
    with pytest.raises(TooLarge) as told:
        check_envelope(body("x" * (room + 1)), ENVELOPE)
    assert (str(told.value), told.value.__context__) == ("", None)


def test_the_envelope_is_counted_as_written_and_not_as_it_came() -> None:
    """A client may write each letter as six, and put spaces wherever it likes."""
    message = call({"a": "\u7ef4" * 5000}, _meta={"name": "\u7ef4" * 60})
    came = json.dumps(message, indent=4).encode()
    assert b"\\u7ef4" * 60 in came
    del message["params"]["arguments"]
    assert len(compact(message)) <= ENVELOPE < len(json.dumps(message, indent=4).encode())
    check_envelope(came, ENVELOPE)


@pytest.mark.parametrize(
    "body",
    [
        compact(["x" * ENVELOPE]),
        compact("x" * ENVELOPE),
        b"{" + b"x" * ENVELOPE,
        b"\xff" * (ENVELOPE + 1),
        b"[" * 100_000,
        b'{"a":' * 1000 + b"1" + b"}" * 1000,
    ],
    ids=["a list", "a text", "broken", "no UTF-8", "open lists", "too deep"],
)
def test_what_is_no_object_is_left_to_the_app(body: bytes) -> None:
    check_envelope(body, ENVELOPE)


def test_a_body_up_to_the_bound_is_not_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asgi_edge, "pydantic_core", None)
    check_envelope(b"x" * ENVELOPE, ENVELOPE)
    with pytest.raises(AttributeError):
        check_envelope(b"x" * (ENVELOPE + 1), ENVELOPE)


# --- the modules ----------------------------------------------------------------------------------


def test_the_modules_import_little_keep_nothing_and_log_nothing() -> None:
    """Decision 3; and the rule that holds for ``brain.mcp``, from where the code came: nothing of
    a request is kept (``tests/mcp/leak/test_protocol.py``, M10-8 criterion 5)."""
    imported: set[str] = set()
    for module in (asgi_call, asgi_edge):
        text = inspect.getsource(module)
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.ImportFrom):
                imported.add(node.module or ".")
            elif isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            # No instance, class or module gets an attribute, and nothing is a global of the code.
            assert not (isinstance(node, ast.Attribute) and not isinstance(node.ctx, ast.Load))
            assert not isinstance(node, ast.Global)
            assert not (isinstance(node, ast.Name) and node.id == "print")
        # The closures of one request count it with ``nonlocal``: they end with the request.
        found = storage(module.__name__, text)
        assert [one for one in found if not one.endswith("global or nonlocal")] == []
    assert imported == {
        "__future__",
        "asyncio",
        "collections.abc",
        "dataclasses",
        "pydantic_core",  # the parser of the SDK, for ``check_envelope``
        "starlette.types",
        "typing",
        "urllib.parse",
    }
