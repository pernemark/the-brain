"""Redirects: every hop re-checked for this source (M04-1 criterion 10)."""

from __future__ import annotations

import pytest

from brain.core.connector_errors import FetchRefused
from brain.testing.fake_fetch import Exchange
from tests.core.fetch_support import SITE, ok, redirect, rig

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    ("location", "reason"),
    [
        ("http://127.0.0.1/", "address"),
        ("http://[::ffff:127.0.0.1]/", "address"),
        ("http://inside.test/", "address"),
        ("http://169.254.169.254/latest/meta-data/", "address"),
        ("http://[fd00:ec2::254]/", "address"),
        ("http://[::1]/", "address"),
        ("http://0.0.0.0/", "address"),
        ("file:///etc/passwd", "redirect_url"),
        ("gopher://site.test/", "redirect_url"),
        ("http://127.1/", "redirect_url"),
        ("http://site.test:22/", "port"),
    ],
)
async def test_redirect_to_a_refused_target_is_refused_at_that_hop(
    location: str, reason: str
) -> None:
    start = "http://site.test/start"
    r = rig([redirect(start, location)], answers={"inside.test": ("10.0.0.1",)})
    with pytest.raises(FetchRefused) as info:
        await r.fetcher.get(start)
    assert info.value.reason == reason
    assert r.transport.urls_asked() == [start]  # nothing was asked of the refused target
    assert len(r.transport.sent) == 1


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
async def test_each_redirect_status_is_followed_with_the_method_kept(status: int) -> None:
    for method in ("GET", "HEAD"):
        r = rig(
            [
                redirect(f"{SITE}/a", "/b", status=status, method=method),
                Exchange(method, f"{SITE}/b", 200, (("Content-Type", "text/plain"),), b"x"),
            ]
        )
        response = await r.fetcher.request(method, f"{SITE}/a")
        assert response.url == f"{SITE}/b"
        assert [hop.method for hop in r.transport.sent] == [method, method]
        assert response.content == (b"x" if method == "GET" else b"")


async def test_limit_at_exactly_max_redirects_passes_and_one_more_is_refused() -> None:
    chain = [redirect(f"{SITE}/{i}", f"/{i + 1}") for i in range(5)] + [ok(f"{SITE}/5")]
    r = rig(chain)
    response = await r.fetcher.get(f"{SITE}/0")
    assert response.url == f"{SITE}/5"
    assert response.redirects == tuple(f"{SITE}/{i}" for i in range(5))
    r.transport.assert_all_used()
    longer = [redirect(f"{SITE}/{i}", f"/{i + 1}") for i in range(6)] + [ok(f"{SITE}/6")]
    r = rig(longer)
    with pytest.raises(FetchRefused) as info:
        await r.fetcher.get(f"{SITE}/0")
    assert info.value.reason == "redirect_limit"
    assert r.transport.urls_asked() == [f"{SITE}/{i}" for i in range(6)]


async def test_lower_max_redirects_per_call() -> None:
    r = rig([redirect(f"{SITE}/0", "/1"), ok(f"{SITE}/1")])
    with pytest.raises(FetchRefused) as info:
        await r.fetcher.get(f"{SITE}/0", max_redirects=0)
    assert info.value.reason == "redirect_limit"
    r = rig([redirect(f"{SITE}/0", "/1"), ok(f"{SITE}/1")], fetch_max_redirects=1)
    assert (await r.fetcher.get(f"{SITE}/0")).url == f"{SITE}/1"


async def test_a_two_url_loop_is_refused() -> None:
    r = rig([redirect(f"{SITE}/a", "/b"), redirect(f"{SITE}/b", "/a")])
    with pytest.raises(FetchRefused) as info:
        await r.fetcher.get(f"{SITE}/a")
    assert info.value.reason == "redirect_loop"
    loop = rig([redirect(f"{SITE}/a", "https://SITE.test:443/a#x")])
    with pytest.raises(FetchRefused) as info:
        await loop.fetcher.get(f"{SITE}/a")
    assert info.value.reason == "redirect_loop"


async def test_a_loop_that_does_not_return_to_the_first_url_is_refused() -> None:
    """Any URL visited before in the request, not only the first (a, then b and c in turn)."""
    r = rig(
        [
            redirect(f"{SITE}/a", "/b"),
            redirect(f"{SITE}/b", "/c"),
            redirect(f"{SITE}/c", "/b"),
        ]
    )
    with pytest.raises(FetchRefused) as info:
        await r.fetcher.get(f"{SITE}/a")
    assert info.value.reason == "redirect_loop"
    assert r.transport.urls_asked() == [f"{SITE}/a", f"{SITE}/b", f"{SITE}/c"]


async def test_each_hop_sends_the_host_of_its_own_url() -> None:
    r = rig(
        [
            redirect(f"{SITE}/a", "https://cdn.test/b"),
            redirect("https://cdn.test/b", "https://other.test:8443/c"),
            ok("https://other.test:8443/c"),
        ],
        fetch_ports=[443, 8443],
    )
    await r.fetcher.get(f"{SITE}/a")
    hosts = [[v for k, v in hop.headers if k.lower() == "host"] for hop in r.transport.sent]
    assert hosts == [["site.test"], ["cdn.test"], ["other.test:8443"]]


async def test_a_relative_location_resolves_against_the_current_url() -> None:
    r = rig(
        [
            redirect(f"{SITE}/docs/a/page?x=1", "../b/next?y=2"),
            redirect(f"{SITE}/docs/b/next?y=2", "//other.test/c"),
            redirect("https://other.test/c", "?z"),
            ok("https://other.test/c?z"),
        ]
    )
    response = await r.fetcher.get(f"{SITE}/docs/a/page?x=1")
    assert response.url == "https://other.test/c?z"


async def test_redirect_hops_resolve_their_name_again() -> None:
    r = rig([redirect(f"{SITE}/a", "https://other.test/b"), ok("https://other.test/b")])
    await r.fetcher.get(f"{SITE}/a")
    assert r.resolver.calls == [("site.test", 443), ("other.test", 443)]


async def test_post_is_never_followed_and_3xx_without_location_is_returned() -> None:
    r = rig([Exchange("POST", f"{SITE}/form", 303, (("Location", "/next"),), b"see other")])
    response = await r.fetcher.request("POST", f"{SITE}/form", body=b"a=1")
    assert response.status == 303
    assert response.header("location") == "/next"
    assert len(r.transport.sent) == 1
    assert r.transport.sent[0].body == b"a=1"
    r = rig([Exchange("GET", f"{SITE}/x", 302, (), b"")])
    assert (await r.fetcher.get(f"{SITE}/x")).status == 302


async def test_two_locations_are_refused() -> None:
    r = rig([Exchange("GET", f"{SITE}/x", 302, (("Location", "/a"), ("Location", "/b")))])
    with pytest.raises(FetchRefused) as info:
        await r.fetcher.get(f"{SITE}/x")
    assert info.value.reason == "redirect_url"


async def test_a_redirect_to_a_name_resolving_to_mixed_answers_is_refused() -> None:
    r = rig(
        [redirect(f"{SITE}/a", "https://mixed.test/")],
        answers={"mixed.test": ("100.128.0.1", "10.0.0.1")},
    )
    with pytest.raises(FetchRefused) as info:
        await r.fetcher.get(f"{SITE}/a")
    assert info.value.reason == "address"
    assert r.transport.urls_asked() == [f"{SITE}/a"]
