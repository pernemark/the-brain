"""Ids, paths, escapes, titles, media types and links (M06-2 decisions 4, 5 and 10). Pure;
synthetic values."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from brain.connectors.confluence import items_policy as policy
from brain.core.connector_api import MAX_PATH_BYTES, MAX_TITLE_BYTES, ItemRef


@pytest.mark.parametrize(
    "value",
    ["123\n", "\u0661\u0662\u0663", " 123", "12a", "", "1" * 20, "+1", "-1", 123, None, "\uff11"],
)
def test_content_ids_fullmatch_ascii(value: object) -> None:
    assert policy.content_id(value) is None


@pytest.mark.parametrize(
    "value", ["att12\n", "att\u0661", "att", "ATT12", "att12 ", "xatt12", "att" + "1" * 20, "12"]
)
def test_attachment_ids_fullmatch_ascii(value: object) -> None:
    assert policy.attachment_id(value) is None


def test_ids_fullmatch_ascii() -> None:
    for refused in ("123\n", "\u0661\u0662\u0663"):
        assert policy.content_id(refused) is None
    assert policy.attachment_id("att12\n") is None
    assert policy.content_id("1" * 19) == "1" * 19
    assert policy.content_id("0") == "0"
    assert policy.attachment_id("att1") == "att1"
    assert policy.item_id("attachment", "1001") is None
    assert policy.item_id("page", "att1") is None
    assert policy.item_id("blogpost", "1001") == "1001"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Plain title", "Plain title"),
        ("a/b", "a%2Fb"),
        ("50%", "50%25"),
        ("back\\slash", "back%5Cslash"),
        ("tab\there", "tab%09here"),
        ("nbsp\u00a0x", "nbsp%C2%A0x"),
        ("\u0301accent", "%CC%81accent"),
        ("a\u0301", "a%CC%81"),  # not NFC: the contract refuses form A, so form B
        ("..", "%2E."),
        (".", "%2E"),
        ("   ", "%20  "),
        ("...x", "...x"),
        ("\u00e5ngstr\u00f6m", "\u00e5ngstr\u00f6m"),
    ],
)
def test_segment_forms(text: str, expected: str) -> None:
    found = policy.segment(text)
    assert found == expected
    assert policy.unsegment(found) == text


@pytest.mark.parametrize("text", ["a/b%c\\d", "\x00\x01", "\ud800 lone", "line\nbreak", "\u2028"])
def test_segments_are_reversible(text: str) -> None:
    found = policy.segment(text)
    assert "/" not in found
    assert policy.unsegment(found) == text


def test_collection_id_is_form_b() -> None:
    assert policy.collection_id("ALPHA") == "ALPHA"
    assert policy.collection_id("A/B,%") == "A%2FB%2C%25"


def test_item_path_falls_back_to_the_id() -> None:
    assert policy.item_path("ALPHA", ("Title", "file.txt"), "att1") == "ALPHA/Title/file.txt"
    long = "x" * (MAX_PATH_BYTES + 1)
    assert policy.item_path("ALPHA", (long,), "1001") == "ALPHA/1001"
    assert policy.item_path("ALPHA", ("",), "1001") == "ALPHA/1001"
    for path in (policy.item_path("ALPHA", ("..",), "1"), policy.item_path("ALPHA", (".",), "1")):
        ItemRef("1", path)


def test_invalid_ref_is_a_digest() -> None:
    one, path = policy.invalid_ref("ALPHA", "page", "12a\nCONF-CANARY-80")
    two, _ = policy.invalid_ref("ALPHA", "page", "12b")
    assert one.startswith("invalid:page:")
    assert one != two
    assert "CONF-CANARY" not in one + path
    ItemRef(one, path)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ({"number": 3}, 3),
        ({"number": 0}, None),
        ({"number": -1}, None),
        ({"number": "3"}, None),
        ({"number": True}, None),
        ({"number": 3.0}, None),
        ({"number": 10**18}, None),
        ({}, None),
        (3, None),
    ],
)
def test_version_number(value: object, expected: int | None) -> None:
    assert policy.version_number(value) == expected


def test_revision_and_change_key() -> None:
    assert policy.revision(7) == "7"
    assert policy.change_key("1001", 7) == "1001:7"
    assert policy.change_key("1001", 7) != policy.change_key("1001", 8)


def test_titles_cleaned() -> None:
    assert policy.clean_title("a\x00b") == "ab"
    assert policy.clean_title("a\ud800b") == "ab"
    long = "\u00e5" * MAX_TITLE_BYTES
    cut = policy.clean_title(long)
    assert len(cut.encode("utf-8")) <= MAX_TITLE_BYTES
    assert cut == "\u00e5" * (MAX_TITLE_BYTES // 2)
    assert policy.clean_title(None) == ""
    assert policy.clean_title(5) == ""


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("text/plain", "text/plain"),
        ("image/png", "image/png"),
        ("text/plain\x07", policy.FALLBACK_MEDIA_TYPE),
        ("text/pl\u00e5in", policy.FALLBACK_MEDIA_TYPE),
        ("text/" + "a" * 251, policy.FALLBACK_MEDIA_TYPE),
        ("text/" + "a" * 250, "text/" + "a" * 250),
        ("text plain", policy.FALLBACK_MEDIA_TYPE),
        ("plain", policy.FALLBACK_MEDIA_TYPE),
        ("", policy.FALLBACK_MEDIA_TYPE),
        (None, policy.FALLBACK_MEDIA_TYPE),
    ],
)
def test_media_type_check(value: object, expected: str) -> None:
    assert policy.media_type(value) == expected


def test_encoded_leaves_nothing_safe() -> None:
    assert policy.encoded("a/b?c#d%e f..\u00e5") == "a%2Fb%3Fc%23d%25e%20f..%C3%A5"
    assert policy.encoded("~-._") == "~-._"
    assert policy.encoded("=&+;,") == "%3D%26%2B%3B%2C"
    for never in ("", ".", ".."):
        assert not policy.requestable(never)
    assert policy.requestable("...")


def test_links_from_base() -> None:
    base = "https://wiki.example.test/confluence"
    assert policy.page_url(base, "1001") == base + "/pages/viewpage.action?pageId=1001"
    assert policy.attachments_url(base, "1002") == (
        base + "/pages/viewpageattachments.action?pageId=1002"
    )


CONTEXT = "/confluence"


@pytest.mark.parametrize(
    "link",
    [
        "/confluence/download/attachments/1003/f.txt",
        "/confluence/download/attachments/10020/f.txt",
        "/confluence/download/attachments/1002/../1003/f.txt",
        "/confluence/download/attachments/1002/%2e%2e/f.txt",
        "/confluence/download/attachments/1002/%2E/f.txt",
        "/confluence/download/attachments/1002/a%2Fb.txt",
        "/confluence/download/attachments/1002/a%5Cb.txt",
        "/confluence/download/attachments/1002//f.txt",
        "/confluence/download/attachments/1002/a\\b.txt",
        "/confluence/download/attachments/1002/f.txt#x",
        "/confluence/download/attachments/1002/",
        "/confluence/download/attachments/1002/f\u00e5.txt",
        "/confluence/download/attachments/1002/f .txt",
        "https://wiki.example.test/confluence/download/attachments/1002/f.txt",
        "//elsewhere.example.test/confluence/download/attachments/1002/f.txt",
        "/download/attachments/1002/f.txt",
        "/confluence/rest/api/content/1002",
        "/confluence/download/attachments/1002/%ff.txt",
        None,
        5,
    ],
)
def test_download_link_refused(link: object) -> None:
    assert policy.download_path(link, CONTEXT, "1002") is None


def test_download_link_accepted() -> None:
    link = "/confluence/download/attachments/1002/f%20%C3%A5.txt?version=1&api=v2"
    assert policy.download_path(link, CONTEXT, "1002") == link
    assert policy.download_path("/download/attachments/1002/f.txt", "", "1002") is not None
    assert policy.download_path(link, CONTEXT, "x") is None


def test_cql_date_is_utc_minutes() -> None:
    moment = datetime(2026, 3, 1, 1, 30, 59, tzinfo=timezone(timedelta(hours=2)))
    assert policy.cql_date(moment) == "2026-02-28 23:30"
    assert policy.cql_date(datetime(2026, 1, 2, 3, 4, tzinfo=UTC)) == "2026-01-02 03:04"
