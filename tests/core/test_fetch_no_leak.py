"""No data in errors, logs or ``repr`` s (M04-1 criterion 13).

The canary goes in turn into a host label, a path, a query, a connector header value, the
credential's secret and username, a response header, a ``Location``, a response body and a DNS
answer's name; each request succeeds or fails as relevant, and the canary appears nowhere.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import pytest

from brain.core.connector_errors import FetchFailed, FetchRefused
from brain.core.fetch_values import Credential
from brain.core.log import JsonFormatter
from brain.core.secret_refs import Secret
from brain.testing.fake_fetch import Exchange
from tests.core.fetch_support import SITE, ok, redirect, rig

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-FETCH"
LOWER = CANARY.lower()


class Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.setFormatter(JsonFormatter())
        self.records: list[logging.LogRecord] = []
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)
        self.lines.append(self.format(record))


@pytest.fixture
def capture() -> Iterator[Capture]:
    handler = Capture()
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield handler
    finally:
        root.removeHandler(handler)
        root.setLevel(level)


def _texts_of(error: BaseException | None) -> list[str]:
    texts: list[str] = []
    seen = 0
    while error is not None and seen < 10:
        texts += [str(error), repr(error), repr(error.args)]
        texts += [repr(error.__cause__), repr(error.__context__)]
        error = error.__cause__ or error.__context__
        seen += 1
    return texts


def _record_texts(capture: Capture) -> list[str]:
    texts = list(capture.lines)
    for record in capture.records:
        texts += [record.getMessage(), repr(record.args), repr(vars(record))]
        if record.exc_info and record.exc_info[1] is not None:
            texts += _texts_of(record.exc_info[1])
    return texts


Case = Callable[[], Awaitable[tuple[Any, list[object]]]]


async def _host_label() -> tuple[Any, list[object]]:
    r = rig([], answers={f"{LOWER}.test": ("10.0.0.1",)})
    return r.fetcher.get(f"https://{LOWER}.test/"), [r.fetcher]


async def _path() -> tuple[Any, list[object]]:
    r = rig([redirect(f"{SITE}/{CANARY}", "http://127.0.0.1/")])
    return r.fetcher.get(f"{SITE}/{CANARY}"), [r.fetcher]


async def _query() -> tuple[Any, list[object]]:
    r = rig([])  # no exchange: the replay transport fails the request
    return r.fetcher.get(f"{SITE}/?q={CANARY}"), [r.fetcher]


async def _header_value() -> tuple[Any, list[object]]:
    r = rig([ok(f"{SITE}/")])
    return r.fetcher.get(SITE, headers={"X-A": f"{CANARY}\r\n"}), [r.fetcher]


async def _secret() -> tuple[Any, list[object]]:
    credential = Credential.bearer(SITE, Secret(CANARY))
    r = rig([redirect(f"{SITE}/", "http://site.test/")])
    return r.fetcher.get(SITE, credential=credential), [credential, r.fetcher]


async def _bad_secret() -> tuple[Any, list[object]]:
    credential = Credential.bearer(SITE, Secret(f"{CANARY}\r\n"))
    r = rig([ok(f"{SITE}/")])
    return r.fetcher.get(SITE, credential=credential), [credential]


async def _username() -> tuple[Any, list[object]]:
    credential = Credential.basic(SITE, CANARY, Secret("s"))
    r = rig(
        [redirect(f"{SITE}/", "https://other.test/"), Exchange("GET", "https://other.test/", 600)]
    )
    return r.fetcher.get(SITE, credential=credential), [credential]


async def _response_header() -> tuple[Any, list[object]]:
    headers = (("X-Bad", f"{CANARY}\x00"), ("Content-Type", f"text/{CANARY}\u00e9"))
    r = rig([Exchange("GET", f"{SITE}/", 200, headers, b"")])
    return r.fetcher.get(SITE, accept=("application/json",)), [r.fetcher]


async def _location() -> tuple[Any, list[object]]:
    r = rig([redirect(f"{SITE}/", f"https://{LOWER}.test:22/{CANARY}")])
    return r.fetcher.get(SITE), [r.fetcher]


async def _bad_location() -> tuple[Any, list[object]]:
    r = rig([redirect(f"{SITE}/", f"/{CANARY} x")])
    return r.fetcher.get(SITE), [r.fetcher]


async def _body() -> tuple[Any, list[object]]:
    r = rig([Exchange("GET", f"{SITE}/", 200, (("Content-Length", "1"),), CANARY.encode())])
    return r.fetcher.get(SITE), [r.fetcher]


async def _gzip_body() -> tuple[Any, list[object]]:
    headers = (("Content-Encoding", "gzip"),)
    r = rig([Exchange("GET", f"{SITE}/", 200, headers, CANARY.encode())])
    return r.fetcher.get(SITE), [r.fetcher]


async def _dns_answer() -> tuple[Any, list[object]]:
    def answer(_: int) -> tuple[str, ...]:
        return (f"{CANARY}",)  # not an address: the fake resolver's own error

    r = rig([], answers={"site.test": answer})
    return r.fetcher.get(SITE), [r.fetcher]


async def _pin() -> tuple[Any, list[object]]:
    r = rig([], answers={f"{LOWER}.test": ("169.254.169.254",)})
    return r.fetcher.pin(f"{LOWER}.test", 443), [r.fetcher]


CASES: dict[str, Case] = {
    "host label": _host_label,
    "path": _path,
    "query": _query,
    "connector header value": _header_value,
    "credential secret": _secret,
    "credential secret refused": _bad_secret,
    "credential username": _username,
    "response header": _response_header,
    "location": _location,
    "bad location": _bad_location,
    "response body": _body,
    "coded body": _gzip_body,
    "dns answer": _dns_answer,
    "pin": _pin,
}


@pytest.mark.parametrize("case", CASES.values(), ids=CASES.keys())
async def test_the_canary_appears_nowhere(case: Case, capture: Capture) -> None:
    pending, objects = await case()
    error: BaseException | None = None
    try:
        await pending
    except (FetchRefused, FetchFailed) as exc:
        error = exc
    assert error is not None
    assert error.__cause__ is None
    assert error.__context__ is None
    assert error.__suppress_context__
    assert error.args == (type(error).table[error.reason],)  # type: ignore[attr-defined]
    texts = _texts_of(error) + _record_texts(capture) + [repr(o) for o in objects]
    for text in texts:
        assert CANARY not in text, text
        assert LOWER not in text, text
    fetch_records = [r for r in capture.records if r.name == "brain.core.fetch"]
    assert len(fetch_records) == 1
    assert set(fetch_records[0].fields) == {"source_id", "reason", "hop"}  # type: ignore[attr-defined]


async def test_a_successful_response_shows_no_data_in_repr(capture: Capture) -> None:
    headers = (("X-Kept", CANARY), ("Content-Type", "text/plain"))
    r = rig([Exchange("GET", f"{SITE}/{CANARY}", 200, headers, CANARY.encode())])
    response = await r.fetcher.get(f"{SITE}/{CANARY}")
    assert CANARY not in repr(response)
    assert CANARY not in str(response)
    assert repr(response) == f"<HttpResponse 200 {len(CANARY)} bytes>"
    assert all(CANARY not in text for text in _record_texts(capture))
    assert capture.records == [] or all(r.name != "brain.core.fetch" for r in capture.records)
