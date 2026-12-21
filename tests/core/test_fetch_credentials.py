"""Credentials go only to their exact origin; connector headers stay on the first origin
(M04-1 criteria 1 and 6). The replay transport records exactly what each hop would send."""

from __future__ import annotations

import base64
import copy
import logging
import pickle

import pytest

from brain.core.connector_errors import FetchRefused, InvalidValue
from brain.core.fetch_adapters import Hop
from brain.core.fetch_values import Credential
from brain.core.secret_refs import Secret
from brain.testing.fake_fetch import ReplayTransport
from tests.core.fetch_support import SITE, entry, ok, redirect, rig

pytestmark = pytest.mark.anyio

TOKEN = "TOKEN-CANARY-0123456789"
NAME = "user-canary"
CUSTOM = ("X-Connector", "connector-value")


def bearer(origin: str = SITE) -> Credential:
    return Credential.bearer(origin, Secret(TOKEN))


def _auth_headers(transport: ReplayTransport) -> list[str | None]:
    return [hop.header("authorization") for hop in transport.sent]


async def test_same_origin_redirect_keeps_the_credential_and_headers() -> None:
    r = rig([redirect(f"{SITE}/a", "/b"), ok(f"{SITE}/b")])
    response = await r.fetcher.get(f"{SITE}/a", credential=bearer(), headers=(CUSTOM,))
    assert response.url == f"{SITE}/b"
    assert response.redirects == (f"{SITE}/a",)
    assert _auth_headers(r.transport) == [f"Bearer {TOKEN}", f"Bearer {TOKEN}"]
    assert all(hop.header("x-connector") == "connector-value" for hop in r.transport.sent)


@pytest.mark.parametrize(
    "target",
    ["https://other.test/b", "https://site.test:8443/b", "https://cdn.test/b"],
)
async def test_cross_origin_redirect_carries_no_credential_and_no_connector_header(
    target: str,
) -> None:
    r = rig([redirect(f"{SITE}/a", target), ok(target)], fetch_ports=[80, 443, 8443])
    await r.fetcher.get(f"{SITE}/a", credential=bearer(), headers=(CUSTOM, ("X-Other", "v")))
    first, second = r.transport.sent
    assert first.header("authorization") == f"Bearer {TOKEN}"
    assert second.header("authorization") is None
    assert {name.lower() for name, _ in second.headers} == {
        "host",
        "user-agent",
        "accept-encoding",
    }
    assert all(TOKEN not in value and "connector" not in value for _, value in second.headers)


async def test_redirect_back_to_the_first_origin_carries_the_credential_again() -> None:
    r = rig(
        [
            redirect(f"{SITE}/a", "https://other.test/b"),
            redirect("https://other.test/b", f"{SITE}/c"),
            ok(f"{SITE}/c"),
        ]
    )
    await r.fetcher.get(f"{SITE}/a", credential=bearer(), headers=(CUSTOM,))
    assert _auth_headers(r.transport) == [f"Bearer {TOKEN}", None, f"Bearer {TOKEN}"]


async def test_downgrade_to_http_on_the_same_host_is_refused() -> None:
    r = rig([redirect(f"{SITE}/a", "http://site.test/b"), ok("http://site.test/b")])
    with pytest.raises(FetchRefused) as info:
        await r.fetcher.get(f"{SITE}/a", credential=bearer())
    assert info.value.reason == "redirect_downgrade"
    assert r.transport.urls_asked() == [f"{SITE}/a"]


async def test_a_credential_for_another_origin_is_not_sent() -> None:
    r = rig([ok(f"{SITE}/a")])
    await r.fetcher.get(f"{SITE}/a", credential=bearer("https://other.test"))
    assert _auth_headers(r.transport) == [None]
    r = rig([ok(f"{SITE}/a")], fetch_ports=[443, 8443])
    await r.fetcher.get(f"{SITE}/a", credential=bearer("https://site.test:8443"))
    assert _auth_headers(r.transport) == [None]


async def test_a_plain_http_credential_needs_the_allow_list_flag() -> None:
    plain = Credential.bearer("http://stand-in.test:8090", Secret(TOKEN))
    answers = {"stand-in.test": ("127.0.0.1",)}
    url = "http://stand-in.test:8090/api"
    refused = rig(
        [ok(url)], answers=answers, allow=[entry("stand-in.test", [8090], ["127.0.0.0/8"])]
    )
    with pytest.raises(FetchRefused) as info:
        await refused.fetcher.get(url, credential=plain)
    assert info.value.reason == "credential"
    assert refused.resolver.calls == []
    assert refused.transport.asked == []
    flagged = entry("stand-in.test", [8090], ["127.0.0.0/8"], plain_http_credentials=True)
    allowed = rig([ok(url)], answers=answers, allow=[flagged])
    await allowed.fetcher.get(url, credential=plain)
    assert _auth_headers(allowed.transport) == [f"Bearer {TOKEN}"]


async def test_the_plain_http_flag_holds_for_the_entry_port_only() -> None:
    """An entry flagged for port 8090 does not let a credential over plain ``http`` reach the
    same host on 8091, though another entry allows that port without the flag."""
    plain = Credential.bearer("http://stand-in.test:8091", Secret(TOKEN))
    url = "http://stand-in.test:8091/api"
    allow = [
        entry("stand-in.test", [8090], ["127.0.0.0/8"], plain_http_credentials=True),
        entry("stand-in.test", [8091], ["127.0.0.0/8"]),
    ]
    r = rig([ok(url)], answers={"stand-in.test": ("127.0.0.1",)}, allow=allow)
    with pytest.raises(FetchRefused) as info:
        await r.fetcher.get(url, credential=plain)
    assert info.value.reason == "credential"
    assert r.transport.asked == []
    await r.fetcher.get(url)  # the port itself is allowed


async def test_basic_credential() -> None:
    r = rig([ok(f"{SITE}/")])
    await r.fetcher.get(SITE, credential=Credential.basic(SITE, NAME, Secret(TOKEN)))
    expected = base64.b64encode(f"{NAME}:{TOKEN}".encode()).decode()
    assert _auth_headers(r.transport) == [f"Basic {expected}"]


@pytest.mark.parametrize("secret", ["a\r\nInjected: x", "a\nb", "nul\x00", "caf\u00e9", "tab\t"])
async def test_a_revealed_secret_outside_visible_ascii_is_refused_before_sending(
    secret: str,
) -> None:
    r = rig([ok(f"{SITE}/")])
    with pytest.raises(FetchRefused) as info:
        await r.fetcher.get(SITE, credential=Credential.bearer(SITE, Secret(secret)))
    assert info.value.reason == "credential"
    assert r.transport.sent == []


async def test_the_transport_refuses_a_credential_for_another_origin() -> None:
    r = rig([ok(f"{SITE}/")])
    hop = await _probe_hop()
    wrong = Hop(
        hop.method,
        hop.url,
        hop.addresses,
        hop.headers,
        bearer("https://other.test"),
        b"",
        hop.policy,
    )
    with pytest.raises(FetchRefused) as info:
        await r.transport.send(wrong)
    assert info.value.reason == "credential"
    assert r.transport.sent == []


async def _probe_hop() -> Hop:
    probe = rig([ok(f"{SITE}/")])
    await probe.fetcher.get(SITE)
    return probe.transport.asked[0]


@pytest.mark.parametrize(
    ("origin", "username"),
    [
        ("https://site.test/", None),
        ("https://site.test/path", None),
        ("ftp://site.test", None),
        ("https://user@site.test", None),
        (SITE, "a:b"),
        (SITE, "a\r\nb"),
        (SITE, " lead"),
        (SITE, "caf\u00e9"),
    ],
)
def test_credential_construction_refuses(origin: str, username: str | None) -> None:
    if username is None:
        with pytest.raises(InvalidValue):
            Credential.bearer(origin, Secret(TOKEN))
    else:
        with pytest.raises(InvalidValue):
            Credential.basic(origin, username, Secret(TOKEN))


def test_credential_hides_the_secret_and_the_username() -> None:
    credential = Credential.basic("HTTPS://Site.TEST:443", NAME, Secret(TOKEN))
    assert credential.origin == SITE
    for text in (repr(credential), str(credential), f"{credential!r}"):
        assert TOKEN not in text
        assert NAME not in text
        assert SITE in text
    with pytest.raises(TypeError):
        pickle.dumps(credential)
    with pytest.raises(TypeError):
        copy.copy(credential)
    with pytest.raises(TypeError):
        copy.deepcopy(credential)
    with pytest.raises(AttributeError):
        credential.origin = "https://other.test"  # type: ignore[misc]
    with pytest.raises(TypeError):
        Credential()
    with pytest.raises(InvalidValue):
        Credential.bearer(SITE, TOKEN)  # type: ignore[arg-type]


async def test_the_secret_leaks_nowhere(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    r = rig(
        [
            redirect(f"{SITE}/a", "https://other.test/b"),
            redirect("https://other.test/b", "http://x.test/"),
        ]
    )
    with pytest.raises(FetchRefused) as info:
        await r.fetcher.get(f"{SITE}/a", credential=Credential.basic(SITE, NAME, Secret(TOKEN)))
    error = info.value
    texts = [
        str(error),
        repr(error),
        repr(error.args),
        repr(error.__cause__),
        repr(error.__context__),
    ]
    texts += [record.getMessage() + repr(record.__dict__) for record in caplog.records]
    texts.append(repr(r.fetcher))
    assert all(TOKEN not in text and NAME not in text for text in texts)
    ok_rig = rig([ok(f"{SITE}/")])
    response = await ok_rig.fetcher.get(SITE, credential=bearer())
    assert TOKEN not in repr(response)
    assert all(TOKEN not in v for _, v in response.headers)
    assert TOKEN not in repr(ok_rig.transport.asked[0])


async def test_the_transport_refuses_a_credential_over_plain_http_without_the_flag() -> None:
    plain = "http://site.test"
    probe = rig([ok(f"{plain}/")])
    await probe.fetcher.get(f"{plain}/")
    hop = probe.transport.asked[0]
    with_credential = Hop(
        hop.method, hop.url, hop.addresses, hop.headers, bearer(plain), b"", hop.policy
    )
    r = rig([ok(f"{plain}/")])
    with pytest.raises(FetchRefused) as info:
        await r.transport.send(with_credential)
    assert info.value.reason == "credential"
    assert r.transport.sent == []
