"""Criterion 6: sitemap parsing. Synthetic documents only (the hostile ones are built here)."""

import gzip
import random
import tracemalloc
import zlib

import pytest

from brain.connectors.web import sitemap_policy
from brain.connectors.web.sitemap_policy import MAX_SITEMAP_ENTRIES, Sitemap, SitemapError, parse
from brain.core import connector_api

NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
LIMIT = 50 * 1024 * 1024
INVALID = SitemapError("sitemap_invalid")
TOO_LARGE = SitemapError("sitemap_too_large")


def urlset(*locs: str, ns: bool = True) -> bytes:
    body = "".join(f"<url><loc>{loc}</loc></url>" for loc in locs)
    return f"<urlset{f' xmlns={chr(34)}{NS}{chr(34)}' if ns else ''}>{body}</urlset>".encode()


def test_a_urlset_with_and_without_the_namespace() -> None:
    expected = Sitemap("urlset", ("https://site.test/a", "https://site.test/b"))
    assert (
        parse(urlset("https://site.test/a", "https://site.test/b"), "application/xml", LIMIT)
        == expected
    )
    assert (
        parse(urlset("https://site.test/a", "https://site.test/b", ns=False), None, LIMIT)
        == expected
    )


def test_a_sitemap_index_with_and_without_the_namespace() -> None:
    for space in (f' xmlns="{NS}"', ""):
        doc = f"<sitemapindex{space}><sitemap><loc>https://site.test/s1.xml</loc></sitemap></sitemapindex>"
        assert parse(doc.encode(), "text/xml", LIMIT) == Sitemap(
            "index", ("https://site.test/s1.xml",)
        )


def test_loc_outside_url_and_other_namespaces_are_ignored() -> None:
    doc = (
        f'<urlset xmlns="{NS}" xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">'
        "<loc>https://site.test/stray</loc>"
        "<url><loc>https://site.test/a</loc><image:image><image:loc>https://site.test/i.png</image:loc></image:image>"
        "<lastmod>2026-01-01</lastmod><extra><loc>https://site.test/nested</loc></extra></url>"
        "<unknown><loc>https://site.test/u</loc></unknown>"
        "<sitemap><loc>https://site.test/wrong-parent</loc></sitemap>"
        "<url><wrong:loc xmlns:wrong='urn:x'>https://site.test/w</wrong:loc></url>"
        "</urlset>"
    )
    assert parse(doc.encode(), None, LIMIT) == Sitemap("urlset", ("https://site.test/a",))


def test_a_sitemap_element_in_a_urlset_and_a_url_in_an_index_are_not_read() -> None:
    doc = f'<sitemapindex xmlns="{NS}"><url><loc>https://site.test/a</loc></url></sitemapindex>'
    assert parse(doc.encode(), None, LIMIT) == Sitemap("index", ())


def test_cdata_entities_and_whitespace_in_loc() -> None:
    doc = urlset(
        "<![CDATA[https://site.test/a?x=1&y=2]]>", "  https://site.test/b?x=1&amp;y=2\n ", ""
    )
    assert parse(doc, None, LIMIT).locations == (  # type: ignore[union-attr]
        "https://site.test/a?x=1&y=2",
        "https://site.test/b?x=1&y=2",
        "",
    )


def test_a_loc_split_across_chunks_and_comments() -> None:
    doc = b"<urlset><url><loc>https://site.test/" + b"a" * 200_000 + b"</loc></url></urlset>"
    assert parse(doc, None, LIMIT) == INVALID  # past MAX_URL_BYTES
    ok = urlset("https://site.test/<!-- c -->b")
    assert parse(ok, None, LIMIT) == Sitemap("urlset", ("https://site.test/b",))


def test_loc_text_past_the_url_byte_bound_is_invalid() -> None:
    limit = connector_api.MAX_URL_BYTES
    assert parse(urlset("h" * limit), None, LIMIT) == Sitemap("urlset", ("h" * limit,))
    assert parse(urlset("h" * (limit + 1)), None, LIMIT) == INVALID


HOSTILE = {
    "dtd": b'<?xml version="1.0"?><!DOCTYPE urlset []><urlset><url><loc>https://site.test/a</loc></url></urlset>',
    "billion laughs": (
        b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">'
        + b"".join(
            b'<!ENTITY lol%d "%s">' % (n, b"&lol%d;" % (n - 1 if n > 1 else 0) * 10)
            for n in range(1, 8)
        ).replace(b"&lol0;", b"&lol;")
        + b"]><urlset><url><loc>&lol7;</loc></url></urlset>"
    ),
    "external file": (
        b'<!DOCTYPE urlset [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        b"<urlset><url><loc>&xxe;</loc></url></urlset>"
    ),
    "external http": (
        b'<!DOCTYPE urlset [<!ENTITY xxe SYSTEM "http://169.254.169.254/latest/meta-data/">]>'
        b"<urlset><url><loc>&xxe;</loc></url></urlset>"
    ),
    "parameter entity": (
        b'<!DOCTYPE urlset [<!ENTITY % p SYSTEM "http://169.254.169.254/x"> %p;]><urlset/>'
    ),
    "undefined entity": b"<urlset><url><loc>&nope;</loc></url></urlset>",
}


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_dtds_and_entities_are_invalid(name: str) -> None:
    tracemalloc.start()
    try:
        assert parse(HOSTILE[name], "application/xml", LIMIT) == INVALID
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 8 * 1024 * 1024  # nothing was expanded


@pytest.mark.parametrize(
    "doc",
    [
        b"",
        b"<",
        b"<urlset>",
        b"<urlset><url></urlset>",
        b"<html><body>hi</body></html>",
        b"<other><url><loc>https://site.test/a</loc></url></other>",
        b'<?xml version="1.0" encoding="nonsense"?><urlset/>',
        b"<urlset/><urlset/>",
        b"not xml",
    ],
)
def test_malformed_documents_are_invalid(doc: bytes) -> None:
    assert parse(doc, "application/xml", LIMIT) == INVALID


def test_deep_nesting_is_invalid() -> None:
    doc = b"<urlset>" + b"<a>" * 100_000 + b"</a>" * 100_000 + b"</urlset>"
    assert parse(doc, None, LIMIT) == INVALID


def test_a_bom_and_leading_whitespace() -> None:
    assert parse(b"\xef\xbb\xbf" + urlset("https://site.test/a"), None, LIMIT).locations == (  # type: ignore[union-attr]
        "https://site.test/a",
    )
    assert parse(b"\n  " + urlset("https://site.test/a"), None, LIMIT).locations == (  # type: ignore[union-attr]
        "https://site.test/a",
    )


def test_text_sitemaps() -> None:
    body = b"https://site.test/a\r\n\n  https://site.test/b  \rhttps://site.test/c\n"
    assert parse(body, "text/plain", LIMIT) == Sitemap(
        "urlset", ("https://site.test/a", "https://site.test/b", "https://site.test/c")
    )
    assert parse(b"\xef\xbb\xbfhttps://site.test/a", "text/plain", LIMIT).locations == (  # type: ignore[union-attr]
        "https://site.test/a",
    )
    assert parse(b"", "text/plain", LIMIT) == Sitemap("urlset", ())


def test_a_text_sitemap_with_invalid_utf8_or_a_huge_line_is_invalid() -> None:
    assert parse(b"https://site.test/\xff\n", "text/plain", LIMIT) == INVALID
    assert parse(b"h" * (connector_api.MAX_URL_BYTES + 1), "text/plain", LIMIT) == INVALID


@pytest.mark.parametrize(
    "media", [None, "text/html", "application/json", "application/octet-stream"]
)
def test_anything_else_is_invalid(media: str | None) -> None:
    assert parse(b"https://site.test/a\n", media, LIMIT) == INVALID


def test_text_plain_with_an_xml_body_is_read_as_xml() -> None:
    assert parse(urlset("https://site.test/a"), "text/plain", LIMIT) == Sitemap(
        "urlset", ("https://site.test/a",)
    )


def test_entry_bound() -> None:
    at = parse(urlset(*[f"https://site.test/{n}" for n in range(MAX_SITEMAP_ENTRIES)]), None, LIMIT)
    over = parse(
        urlset(*[f"https://site.test/{n}" for n in range(MAX_SITEMAP_ENTRIES + 1)]), None, LIMIT
    )
    assert isinstance(at, Sitemap)
    assert isinstance(over, Sitemap)
    assert (len(at.locations), at.truncated) == (MAX_SITEMAP_ENTRIES, False)
    assert (len(over.locations), over.truncated) == (MAX_SITEMAP_ENTRIES, True)
    assert over.locations[-1] == f"https://site.test/{MAX_SITEMAP_ENTRIES - 1}"
    lines = "\n".join(f"https://site.test/{n}" for n in range(MAX_SITEMAP_ENTRIES + 1)).encode()
    text = parse(lines, "text/plain", LIMIT)
    assert isinstance(text, Sitemap)
    assert (len(text.locations), text.truncated) == (
        MAX_SITEMAP_ENTRIES,
        True,
    )
    exact = parse(lines[: lines.rindex(b"\n")], "text/plain", LIMIT)
    assert isinstance(exact, Sitemap)
    assert not exact.truncated


def test_gzip_sitemap_and_magic_beats_the_media_type() -> None:
    packed = gzip.compress(urlset("https://site.test/a"))
    for media in ("application/gzip", "application/x-gzip", "application/xml", None, "text/plain"):
        assert parse(packed, media, LIMIT) == Sitemap("urlset", ("https://site.test/a",))
    assert parse(gzip.compress(b"https://site.test/t\n"), "application/gzip", LIMIT) == Sitemap(
        "urlset", ("https://site.test/t",)
    )


def test_gzip_output_bound() -> None:
    doc = urlset("https://site.test/a")
    packed = gzip.compress(doc)
    assert parse(packed, None, len(doc)) == Sitemap("urlset", ("https://site.test/a",))
    assert parse(packed, None, len(doc) - 1) == TOO_LARGE


def test_a_gzip_bomb_is_stopped_with_bounded_memory() -> None:
    packer = zlib.compressobj(9, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
    chunk = b"\x00" * (1024 * 1024)
    parts = [packer.compress(chunk) for _ in range(200)]  # 200 MiB of zeros
    parts.append(packer.flush())
    bomb = b"".join(parts)
    assert len(bomb) < 1024 * 1024
    tracemalloc.start()
    try:
        assert parse(bomb, "application/gzip", 1024 * 1024) == TOO_LARGE
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 6 * 1024 * 1024


def test_corrupt_truncated_and_multi_member_gzip() -> None:
    packed = gzip.compress(urlset("https://site.test/a"))
    assert parse(packed[:-6], None, LIMIT) == INVALID  # truncated
    assert parse(packed[:12], None, LIMIT) == INVALID
    assert parse(packed[:20] + b"\xff" * 10 + packed[30:], None, LIMIT) == INVALID  # corrupt
    assert parse(packed + gzip.compress(urlset("https://site.test/b")), None, LIMIT) == INVALID
    assert parse(packed + b"\x00\x00", None, LIMIT) == INVALID  # trailing bytes
    assert parse(b"\x1f\x8b", None, LIMIT) == INVALID
    assert parse(gzip.compress(b"\xff\xfe\x00"), None, LIMIT) == INVALID


def test_an_oversized_plain_document_is_too_large() -> None:
    doc = urlset("https://site.test/a")
    assert parse(doc, None, len(doc)) == Sitemap("urlset", ("https://site.test/a",))
    assert parse(doc, None, len(doc) - 1) == TOO_LARGE


def test_arguments_are_checked() -> None:
    for args in (
        (b"", "x", 0),
        ("text", None, 1),
        (b"", 3, 1),
        (b"", None, True),
        (bytearray(b"x"), None, 1),
    ):
        with pytest.raises(connector_api.InvalidValue):
            parse(*args)
    with pytest.raises(connector_api.InvalidValue):
        SitemapError("other")


def test_random_bytes_only_give_the_documented_results() -> None:
    rng = random.Random(20261224)
    seeds = [urlset("https://site.test/a"), b"https://site.test/a\n", gzip.compress(urlset("x"))]
    for _ in range(1000):
        if rng.random() < 0.5:
            blob = bytes(rng.randrange(256) for _ in range(rng.randint(0, 300)))
        else:
            mutated = bytearray(rng.choice(seeds))
            for _ in range(rng.randint(1, 6)):
                if mutated:
                    mutated[rng.randrange(len(mutated))] = rng.randrange(256)
            blob = bytes(mutated)
        media = rng.choice([None, "application/xml", "text/plain", "application/gzip", "text/html"])
        result = parse(blob, media, 10_000)
        assert isinstance(result, Sitemap | SitemapError)
        if isinstance(result, SitemapError):
            assert result.reason in (sitemap_policy.INVALID, sitemap_policy.TOO_LARGE)
        else:
            assert result.kind in ("urlset", "index")


def test_a_full_sitemap_is_read_without_building_a_tree() -> None:
    """50 000 entries peak at about 4 MiB; a document tree would be several times that."""
    items = "".join(
        f"<url><loc>https://site.test/p/{n}</loc><lastmod>2026-01-01</lastmod></url>"
        for n in range(MAX_SITEMAP_ENTRIES)
    )
    body = f"<urlset>{items}</urlset>".encode()
    tracemalloc.start()
    try:
        result = parse(body, "application/xml", LIMIT)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert isinstance(result, Sitemap)
    assert len(result.locations) == MAX_SITEMAP_ENTRIES
    assert peak < 12 * 1024 * 1024
