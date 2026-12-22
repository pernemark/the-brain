"""``fetch`` and content of the Confluence connector (M06-2 criterion 9, decisions 9 and 10).

Synthetic site under ``example.test``; every title, body and file name is invented.
"""

from __future__ import annotations

import pytest

from brain.connectors.confluence.errors import ConfluenceError
from brain.core.connector_api import MAX_TITLE_BYTES, ItemGone, ItemRef, ItemTooLarge
from brain.core.fetch_policy import parse_url

from .server import (
    BASE,
    CONTEXT,
    ELSEWHERE,
    PAGE_FETCH,
    FakeSite,
    Json,
    api,
    attachment,
    basic_site,
    blog,
    connector,
    page,
    serve,
    source,
    space_body,
    status,
)

pytestmark = pytest.mark.anyio
REF = ItemRef("1001", "ALPHA/x")


def _site(*contents: Json) -> FakeSite:
    return FakeSite(spaces={"ALPHA": space_body("ALPHA")}, contents=list(contents))


async def _fetch(site: FakeSite, ident: str = "1001", limit: int | None = None) -> object:
    return await connector().fetch(
        source(serve(site), "ALPHA", limit=limit), ItemRef(ident, "ALPHA/x")
    )


async def test_storage_body_only() -> None:
    storage = "<p>CONF-CANARY-90 storage \u00e5</p>"
    one = page("1001", "ALPHA", body={"storage": {"value": storage, "representation": "storage"}})
    found = await _fetch(_site(one))
    assert found.content == storage.encode("utf-8")  # type: ignore[attr-defined]
    assert found.media_type == "text/html; charset=utf-8"  # type: ignore[attr-defined]
    post = blog("1003", "ALPHA")
    assert (await _fetch(_site(post), "1003")).content == (  # type: ignore[attr-defined]
        post["body"]["storage"]["value"].encode()
    )
    rendered = {"value": "<p>CONF-CANARY-91 rendered</p>", "representation": "view"}
    for body in (
        {"view": rendered},
        {"export_view": rendered},
        {"storage": rendered},
        {"storage": {"value": 5, "representation": "storage"}},
        {},
    ):
        with pytest.raises(ConfluenceError):
            await _fetch(_site(page("1001", "ALPHA", body=body)))


async def test_rendered_view_never_used() -> None:
    """The storage body keeps an include macro as markup; the rendered view, which would show
    the included page's canary, is never asked for or used."""
    macro = (
        '<ac:structured-macro ac:name="include"><ac:parameter ac:name="">'
        '<ac:link><ri:page ri:content-title="Hidden" /></ac:link></ac:parameter>'
        "</ac:structured-macro>"
    )
    hidden = "CONF-CANARY-92 restricted text of another page"
    body = {
        "storage": {"value": macro, "representation": "storage"},
        "view": {"value": f"<p>{hidden}</p>", "representation": "view"},
        "export_view": {"value": f"<p>{hidden}</p>", "representation": "export_view"},
    }
    site = _site(page("1001", "ALPHA", body=body))
    transport = serve(site)
    found = await connector().fetch(source(transport, "ALPHA"), REF)
    assert found.content == macro.encode()
    assert b"CONF-CANARY-92" not in found.content
    for url in transport.urls_asked():
        for word in ("view", "export_view", "styled_view", "editor"):
            assert word not in url.split("expand=")[-1], url
    assert transport.urls_asked() == [api("content", "1001", query=[("expand", PAGE_FETCH)])]


async def test_canonical_url_from_base() -> None:
    site = basic_site()
    for body in site.contents:
        body["_links"]["webui"] = ELSEWHERE
        body["_links"]["base"] = ELSEWHERE
    given = source(serve(site), "ALPHA")
    expected = {
        "1001": BASE + "/pages/viewpage.action?pageId=1001",
        "1003": BASE + "/pages/viewpage.action?pageId=1003",
        "att2001": BASE + "/pages/viewpageattachments.action?pageId=1002",
    }
    for ident, url in expected.items():
        found = await connector().fetch(given, ItemRef(ident, "ALPHA/x"))
        assert found.canonical_url == url
        assert parse_url(url).text == url
        assert found.source_revision == ("1" if ident.startswith("att") else "3")
        assert found.owner is None


LINKS = {
    "other container": f"{CONTEXT}/download/attachments/1003/f.txt",
    "dot dot": f"{CONTEXT}/download/attachments/1002/../1003/f.txt",
    "encoded dot dot": f"{CONTEXT}/download/attachments/1002/%2e%2e/1003/f.txt",
    "scheme": f"https://wiki.example.test{CONTEXT}/download/attachments/1002/f.txt",
    "authority": f"//elsewhere.example.test{CONTEXT}/download/attachments/1002/f.txt",
    "double slash": f"{CONTEXT}/download/attachments/1002//f.txt",
    "backslash": f"{CONTEXT}/download/attachments/1002/a\\..\\b.txt",
    "no context": "/download/attachments/1002/f.txt",
    "absent": None,
}


@pytest.mark.parametrize("name", list(LINKS))
async def test_download_link_containment(name: str) -> None:
    site = basic_site()
    att = site.contents[3]
    if LINKS[name] is None:
        del att["_links"]["download"]
    else:
        att["_links"]["download"] = LINKS[name]
    transport = serve(site)
    given = source(transport, "ALPHA")
    found = await connector().discover(given)
    entry = next(e for e in found.items if e.ref.external_id == "att2001")
    assert (entry.status, entry.reason) == ("skipped", "invalid_download")
    with pytest.raises(ConfluenceError) as caught:
        await connector().fetch(given, ItemRef("att2001", "ALPHA/x"))
    assert caught.value.reason == "download"
    assert not any("/download/" in url for url in transport.urls_asked())


async def test_attachment_bytes_and_media_type() -> None:
    site = basic_site()
    transport = serve(site)
    found = await connector().fetch(source(transport, "ALPHA"), ItemRef("att2001", "ALPHA/x"))
    assert found.content == b"CONF-CANARY-8 bytes of att2001"
    assert found.media_type == "text/plain"
    assert found.path.startswith("ALPHA/")
    downloads = [h for h in transport.sent if "/download/" in h.url]
    assert len(downloads) == 1
    assert downloads[0].header("Accept") is None


@pytest.mark.parametrize("state", ["trashed", "draft", "historical", "archived"])
async def test_gone_and_too_large(state: str) -> None:
    with pytest.raises(ItemGone):
        await _fetch(_site(page("1001", "ALPHA", status=state)))
    site = basic_site()
    site.contents[3]["status"] = state
    with pytest.raises(ItemGone):
        await _fetch(site, "att2001")


async def test_gone_by_status_and_too_large_by_limit() -> None:
    for code in (404, 410):
        gone = status(api("content", "1001", query=[("expand", PAGE_FETCH)]), code)
        with pytest.raises(ItemGone):
            await connector().fetch(source(serve(basic_site(), gone), "ALPHA"), REF)
    body = "<p>" + "x" * 100 + "</p>"
    big = page("1001", "ALPHA", body={"storage": {"value": body, "representation": "storage"}})
    with pytest.raises(ItemTooLarge):
        await _fetch(_site(big), limit=len(body) - 1)
    assert (await _fetch(_site(big), limit=len(body))).content == body.encode()  # type: ignore[attr-defined]
    with pytest.raises(ItemTooLarge):
        await _fetch(basic_site(), "att2001", limit=5)
    # an attachment whose container went is gone as well
    site = basic_site()
    site.contents[3]["container"]["status"] = "trashed"
    with pytest.raises(ItemGone):
        await _fetch(site, "att2001")
    # a type that does not match the id's kind
    with pytest.raises(ItemGone):
        await _fetch(_site(page("1001", "ALPHA", type="comment")))


async def test_moved_out_of_space_is_gone() -> None:
    moved = page("1001", "BETA")
    site = FakeSite(
        spaces={"ALPHA": space_body("ALPHA"), "BETA": space_body("BETA")}, contents=[moved]
    )
    with pytest.raises(ItemGone):
        await _fetch(site)
    holder = page("1002", "BETA")
    att = attachment("att2001", holder)
    with pytest.raises(ItemGone):
        await _fetch(FakeSite(spaces=site.spaces, contents=[holder, att]), "att2001")


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("application/pdf", "application/pdf"),
        ("text/plain\x01", "application/octet-stream"),
        ("text/pl\u00e5in", "application/octet-stream"),
        ("text/" + "a" * 251, "application/octet-stream"),
        (5, "application/octet-stream"),
    ],
)
async def test_media_type_check(given: object, expected: str) -> None:
    site = basic_site()
    site.contents[3]["metadata"] = {"mediaType": given}
    found = await _fetch(site, "att2001")
    assert found.media_type == expected  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("CONF-CANARY-93 a\x00b", "CONF-CANARY-93 ab"),
        ("CONF-CANARY-94 a\ud800b", "CONF-CANARY-94 ab"),
        ("\u00e5" * MAX_TITLE_BYTES, "\u00e5" * (MAX_TITLE_BYTES // 2)),
    ],
)
async def test_titles_cleaned(title: str, expected: str) -> None:
    found = await _fetch(_site(page("1001", "ALPHA", title=title)))
    assert found.title == expected  # type: ignore[attr-defined]
    assert found.content  # type: ignore[attr-defined]
