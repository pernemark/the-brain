"""Requests of the Confluence client: one origin, the credential, encoding and paging (M06-2
criteria 3, 4 and 7). Synthetic site under ``example.test``."""

from __future__ import annotations

import logging

import pytest

from brain.connectors.confluence.access_reads import SpaceGrants
from brain.connectors.confluence.errors import ConfluenceError
from brain.core.connector_api import ItemDenied, ItemGone, ItemRef
from brain.core.fetch_policy import parse_url
from brain.testing.fake_fetch import Exchange

from .server import (
    BASE,
    ELSEWHERE,
    NOW,
    ORIGIN,
    PAGE_FETCH,
    TOKEN,
    FakeSite,
    Reads,
    api,
    basic_site,
    connector,
    discover_cql,
    grants,
    page,
    restriction,
    search_page,
    serve,
    source,
    space_body,
    status,
    user,
    values,
)

pytestmark = pytest.mark.anyio


async def _everything(site: FakeSite, reads: Reads | None = None) -> list[str]:
    transport = serve(site)
    given = source(transport, "ALPHA")
    checked = connector(reads or Reads())
    found = await checked.discover(given)
    await checked.changes(given, None)
    for entry in found.items:
        await checked.fetch(given, entry.ref)
        await checked.permissions(given, entry.ref)
    return [hop.url for hop in transport.sent]


async def test_every_hop_is_the_base_origin(caplog: pytest.LogCaptureFixture) -> None:
    site = basic_site()
    site.extra.append(search_page(discover_cql("ALPHA", "page"), 0, site.contents[:2]))
    transport = serve(site)
    given = source(transport, "ALPHA")
    checked = connector(Reads())
    with caplog.at_level(logging.DEBUG):
        found = await checked.discover(given)
        for entry in found.items:
            await checked.fetch(given, entry.ref)
            await checked.permissions(given, entry.ref)
    assert transport.sent
    downloads = 0
    for hop in transport.sent:
        assert hop.url.startswith(BASE + "/"), hop.url
        assert hop.header("Authorization") == f"Bearer {TOKEN}"
        if hop.url.startswith(BASE + "/download/"):
            downloads += 1
            assert hop.header("Accept") is None
        else:
            assert hop.url.startswith(BASE + "/rest/api/"), hop.url
            assert hop.header("Accept") == "application/json"
    assert downloads == 1
    assert "elsewhere" not in " ".join(transport.urls_asked())


@pytest.mark.parametrize("target", [api("space", "BETA"), ELSEWHERE])
async def test_redirect_is_not_followed(target: str) -> None:
    """A 302 to the same origin, or to another origin, raises and is never followed."""
    moved = Exchange("GET", api("space", "ALPHA"), 302, (("Location", target),), b"")
    site = basic_site()
    site.spaces["BETA"] = space_body("BETA")
    transport = serve(site, moved)
    with pytest.raises(ConfluenceError):
        await connector().discover(source(transport, "ALPHA"))
    assert [hop.url for hop in transport.sent] == [api("space", "ALPHA")]
    moved_page = Exchange(
        "GET", api("content", "1001", query=[("expand", PAGE_FETCH)]), 302, (("Location", target),)
    )
    transport = serve(site, moved_page)
    with pytest.raises(ConfluenceError):
        await connector().fetch(source(transport, "ALPHA"), ItemRef("1001", "ALPHA/x"))
    assert len(transport.sent) == 1


async def test_next_link_is_ignored_for_paging() -> None:
    """A ``next`` link pointing to another host and path is only a flag: the next request is
    built from ``start`` and the returned count."""
    one, two = page("1001", "ALPHA"), page("1002", "ALPHA")
    cql = discover_cql("ALPHA", "page")
    pages = [
        search_page(cql, 0, [one], total=2, more=True),
        search_page(cql, 1, [two], total=2),
    ]
    site = FakeSite(spaces={"ALPHA": space_body("ALPHA")}, contents=[one, two])
    transport = serve(site, *pages)
    found = await connector().discover(source(transport, "ALPHA"))
    assert {e.ref.external_id for e in found.items} == {"1001", "1002"}
    for url in transport.urls_asked():
        assert url.startswith(BASE + "/rest/api/"), url
    assert not any(u.startswith(ORIGIN + "/rest") or "999" in u for u in transport.urls_asked())


async def test_token_only_as_credential(caplog: pytest.LogCaptureFixture) -> None:
    site = basic_site()
    site.extra.append(status(api("space", "GONE"), 404))
    with caplog.at_level(logging.DEBUG):
        urls = await _everything(site)
        transport = serve(site)
        with pytest.raises(ConfluenceError) as caught:
            await connector().discover(source(transport, "GONE"))
    for url in urls:
        assert TOKEN not in url
    for hop in transport.sent:
        others = [value for name, value in hop.headers if name.lower() != "authorization"]
        assert not any(TOKEN in value for value in others)
    error = caught.value
    assert TOKEN not in f"{error} {error!r} {error.args}"
    for record in caplog.records:
        assert TOKEN not in f"{record.getMessage()} {record.args} {record.__dict__}"


async def test_html_error_bodies_keep_their_status() -> None:
    """``accept`` is left unset: a 404 or 401 with an HTML body still reaches the client."""
    gone = status(api("content", "1001", query=[("expand", PAGE_FETCH)]), 404)
    denied = status(api("content", "1002", query=[("expand", PAGE_FETCH)]), 401)
    transport = serve(basic_site(), gone, denied)
    given = source(transport, "ALPHA")
    with pytest.raises(ItemGone):
        await connector().fetch(given, ItemRef("1001", "ALPHA/x"))
    with pytest.raises(ItemDenied):
        await connector().fetch(given, ItemRef("1002", "ALPHA/y"))


WEIRD = "a/b?c#d%e f..\u00e5"


async def test_values_are_one_encoded_segment() -> None:
    """Group names with reserved characters stay one encoded path segment; ``.``, ``..`` and
    the empty name are never requested, and their membership stays unknown."""
    root = page("1001", "ALPHA")
    names = [WEIRD.lower(), "..", ".", "", "team"]
    site = FakeSite(
        spaces={"ALPHA": space_body("ALPHA")},
        contents=[root],
        restrictions={"1001": restriction(groups=names)},
        groups={WEIRD.lower(): ["u1"], "team": ["u1"], "staff": ["u2"]},
    )
    reads = Reads(
        spaces={"ALPHA": SpaceGrants(grants(groups=["staff"]), False, NOW)},
        active={"u1": True, "u2": True},
    )
    transport = serve(site)
    given = source(transport, "ALPHA")
    evidence = await connector(reads).permissions(given, ItemRef("1001", "ALPHA/x"))
    asked = transport.urls_asked()
    segment = "a%2Fb%3Fc%23d%25e%20f..%C3%A5"
    member = f"{BASE}/rest/api/group/{segment}/member?start=0&limit=200"
    assert parse_url(member).text in asked
    for never in ("/group/../", "/group/./", "/group//", "/group/%2E", "/group/%2e"):
        assert not any(never in url for url in asked), never
    # staff is granted only at the space level and its one member u2 is not in the
    # restriction's groups; u1 is in the restriction's groups but not the space level.
    assert values(evidence) == set()
    reads.spaces["ALPHA"] = SpaceGrants(grants(users=["u1"]), False, NOW)
    evidence = await connector(reads).permissions(given, ItemRef("1001", "ALPHA/x"))
    assert values(evidence) == {user("u1")}


async def test_inconsistent_page_raises() -> None:
    cql = discover_cql("ALPHA", "page")
    one = page("1001", "ALPHA")
    cases = {
        "empty page not last": [search_page(cql, 0, [], total=5, more=True)],
        "another start": [search_page(cql, 0, [one], override={"start": 1})],
        "size differs": [search_page(cql, 0, [one], override={"size": 2})],
        "results not a list": [search_page(cql, 0, [one], override={"results": {"a": one}})],
        "start text": [search_page(cql, 0, [one], override={"start": "0"})],
        "no totalSize": [search_page(cql, 0, [one], total="absent")],
        "links not an object": [search_page(cql, 0, [one], _links=[ELSEWHERE])],
    }
    for name, extra in cases.items():
        site = FakeSite(spaces={"ALPHA": space_body("ALPHA")}, contents=[one])
        transport = serve(site, *extra)
        with pytest.raises(ConfluenceError):
            await connector().discover(source(transport, "ALPHA"))
        searches = [u for u in transport.urls_asked() if "/content/search?" in u]
        assert len(searches) == 1, name


async def test_paging_advances_by_returned_count() -> None:
    """A server that returns 10 results to a ``limit`` of 100 is paged on from ``start`` + 10."""
    cql = discover_cql("ALPHA", "page")
    pages_ = [page(str(1000 + n), "ALPHA") for n in range(25)]
    served = [
        search_page(cql, 0, pages_[:10], total=25, more=True),
        search_page(cql, 10, pages_[10:20], total=25, more=True),
        search_page(cql, 20, pages_[20:], total=25),
    ]
    site = FakeSite(spaces={"ALPHA": space_body("ALPHA")}, contents=pages_)
    transport = serve(site, *served)
    found = await connector().discover(source(transport, "ALPHA"))
    starts = [
        u.split("start=")[1].split("&")[0]
        for u in transport.urls_asked()
        if "/content/search?" in u and "type%20%3D%20page%20" in u
    ]
    assert starts == ["0", "10", "20"]
    assert len(found.items) == 25
