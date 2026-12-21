"""Text the layer hands back and takes in (M04-1 criterion 9, the M02-15 rules)."""

from __future__ import annotations

import pytest

from brain.core import fetch_header_policy, text_policy
from brain.core.connector_errors import FetchRefused, InvalidValue
from brain.core.fetch_header_policy import LAYER_HEADERS
from brain.testing.fake_fetch import Exchange
from tests.core.fetch_support import SITE, ok, redirect, rig

pytestmark = pytest.mark.anyio

# The criterion's bound, written out so a change to the module's constant turns a test red.
MAX_HEADER_VALUE_BYTES = 8 * 1024

BAD_VALUES = {
    "nul": "a\x00b",
    "lone surrogate": "a\ud800b",
    "cr": "a\rb",
    "lf": "a\nb",
    "above 0x7e": "caf\u00e9",
    "del": "a\x7fb",
    "one byte over": "x" * (MAX_HEADER_VALUE_BYTES + 1),
    "leading space": " a",
    "trailing tab": "a\t",
}


@pytest.mark.parametrize("value", BAD_VALUES.values(), ids=BAD_VALUES.keys())
async def test_a_response_header_failing_the_text_rules_is_dropped_and_counted(
    value: str,
) -> None:
    headers = (
        ("Content-Type", "text/plain"),
        ("X-Bad-Name-Hidden", value),
        ("X-Good", "fine value\twith tab"),
        ("Set-Cookie", "session=1"),
    )
    r = rig([Exchange("GET", f"{SITE}/", 200, headers, b"ok")])
    response = await r.fetcher.get(SITE)
    assert response.headers == (("content-type", "text/plain"), ("x-good", "fine value\twith tab"))
    assert response.dropped_headers == 1
    assert response.header("X-BAD-NAME-HIDDEN") is None
    assert response.header("set-cookie") is None
    for name, kept in response.headers:
        assert fetch_header_policy.is_token(name)
        assert name == name.lower()
        assert text_policy.text_ok(kept, MAX_HEADER_VALUE_BYTES)


async def test_a_value_exactly_at_the_bound_is_kept() -> None:
    value = "x" * MAX_HEADER_VALUE_BYTES
    r = rig([Exchange("GET", f"{SITE}/", 200, (("X-Big", value),), b"")])
    response = await r.fetcher.get(SITE)
    assert response.header("x-big") == value
    assert response.dropped_headers == 0


@pytest.mark.parametrize("name", ["bad name", "bad\x00", "na\u00efve", "", "a:b", "\ud800"])
async def test_a_header_name_that_is_not_a_token_is_dropped(name: str) -> None:
    r = rig([Exchange("GET", f"{SITE}/", 200, ((name, "v"), ("Ok", "v")), b"")])
    response = await r.fetcher.get(SITE)
    assert response.headers == (("ok", "v"),)
    assert response.dropped_headers == 1


async def test_media_type_and_charset() -> None:
    cases = {
        'Text/HTML; Charset="UTF-8"': ("text/html", "utf-8"),
        "application/json": ("application/json", None),
        "text/plain; charset=" + "x" * 41: ("text/plain", None),
        "text/plain; charset=a b": ("text/plain", None),
        "nonsense": (None, None),
        "text/\u00e9": (None, None),
    }
    for value, expected in cases.items():
        r = rig([Exchange("GET", f"{SITE}/", 200, (("Content-Type", value),), b"")])
        response = await r.fetcher.get(SITE)
        assert (response.media_type, response.charset) == expected, value
    two = rig(
        [Exchange("GET", f"{SITE}/", 200, (("Content-Type", "a/b"), ("Content-Type", "c/d")))]
    )
    assert (await two.fetcher.get(SITE)).media_type is None


@pytest.mark.parametrize(
    "header",
    [
        ("X-Ok", "a\r\nInjected: 1"),
        ("X-Ok", "a\x00"),
        ("X-Ok", "caf\u00e9"),
        ("Bad Name", "v"),
        ("Bad\r\nName", "v"),
        ("", "v"),
    ],
)
async def test_a_connector_header_with_bad_text_is_refused(header: tuple[str, str]) -> None:
    r = rig([ok(f"{SITE}/")])
    with pytest.raises(FetchRefused) as info:
        await r.fetcher.get(SITE, headers=(header,))
    assert info.value.reason == "request_header"
    assert r.transport.asked == []


# Criterion 9's list, written out here (not read from the module) so that dropping a name from
# ``LAYER_HEADERS`` turns a test red.
CRITERION_9_NAMES = (
    "Host",
    "Content-Length",
    "Transfer-Encoding",
    "Connection",
    "Keep-Alive",
    "Upgrade",
    "TE",
    "Trailer",
    "Expect",
    "Accept-Encoding",
    "User-Agent",
    "Cookie",
    "Authorization",
    "Forwarded",
)
FORBIDDEN_NAMES = [*CRITERION_9_NAMES, "Proxy-Authorization", "proxy-connection", "PROXY-X"]


def test_layer_headers_are_the_criterion_list() -> None:
    assert len(CRITERION_9_NAMES) == 14
    assert {name.lower() for name in CRITERION_9_NAMES} == LAYER_HEADERS


@pytest.mark.parametrize("name", FORBIDDEN_NAMES)
async def test_each_forbidden_connector_header_is_refused(name: str) -> None:
    for spelled in (name, name.upper(), name.title()):
        r = rig([ok(f"{SITE}/")])
        with pytest.raises(FetchRefused) as info:
            await r.fetcher.get(SITE, headers={spelled: "v"})
        assert info.value.reason == "request_header"


async def test_too_many_connector_headers_are_refused() -> None:
    r = rig([ok(f"{SITE}/")])
    await r.fetcher.get(SITE, headers=tuple((f"X-H{i}", "v") for i in range(32)))
    with pytest.raises(FetchRefused):
        await r.fetcher.get(SITE, headers=tuple((f"X-H{i}", "v") for i in range(33)))


async def test_accept_header_and_accept_argument_together_are_refused() -> None:
    r = rig([ok(f"{SITE}/")])
    with pytest.raises(FetchRefused):
        await r.fetcher.get(SITE, headers={"Accept": "text/plain"}, accept=("text/plain",))
    await r.fetcher.get(SITE, headers={"Accept": "text/plain"})
    assert r.transport.sent[-1].header("accept") == "text/plain"


@pytest.mark.parametrize(
    "headers",
    [{"x": 1}, {b"x": "v"}, (("x", "v", "w"),), [("x", "v")], (["x", "v"],), "x: v"],
)
async def test_headers_of_the_wrong_type_are_invalid(headers: object) -> None:
    r = rig([ok(f"{SITE}/")])
    with pytest.raises(InvalidValue):
        await r.fetcher.get(SITE, headers=headers)


@pytest.mark.parametrize(
    "location",
    [
        "/a b",
        "/a\\b",
        "https://user@other.test/",
        "https://other.test/\u00e9",
        "https://[fe80::1%25eth0]/",
        "https://[fe80::1%eth0]/",
        "/\x00",
        "/\r\nX: y",
    ],
)
async def test_a_bad_location_is_refused(location: str) -> None:
    r = rig([redirect(f"{SITE}/a", location)])
    with pytest.raises(FetchRefused) as info:
        await r.fetcher.get(f"{SITE}/a")
    assert info.value.reason == "redirect_url"
    assert r.transport.urls_asked() == [f"{SITE}/a"]


async def test_every_returned_str_passes_text_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    """The layer calls ``text_policy.text_ok`` itself (no inline copy): a predicate that also
    refuses a marker makes the layer drop the header and refuse the URL that hold it."""
    original = text_policy.text_ok

    def stricter(value: object, max_bytes: int) -> bool:
        return original(value, max_bytes) and not (isinstance(value, str) and "MARKER" in value)

    monkeypatch.setattr(text_policy, "text_ok", stricter)
    r = rig([Exchange("GET", f"{SITE}/", 200, (("X-A", "has MARKER"), ("X-B", "fine")), b"")])
    response = await r.fetcher.get(SITE)
    assert response.headers == (("x-b", "fine"),)
    assert response.dropped_headers == 1
    with pytest.raises(FetchRefused) as info:
        await r.fetcher.get(f"{SITE}/MARKER")
    assert info.value.reason == "url"
    with pytest.raises(FetchRefused) as info:
        await r.fetcher.get(SITE, headers={"X-C": "MARKER"})
    assert info.value.reason == "request_header"
