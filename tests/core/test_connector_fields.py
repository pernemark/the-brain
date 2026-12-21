"""Value checks tightened by M02-7: ports (criterion 5), paths (criterion 6) and media types
(amendment M02-9 1). Every refusal is ``InvalidValue`` with fixed text. Synthetic values only.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from brain.core import connector_fields
from brain.core.connector_api import Change, DiscoveredItem, FetchedItem, InvalidValue, ItemRef
from brain.core.content_store import BlobRef, validate_media_type
from brain.core.media_types import MAX_MEDIA_TYPE_LENGTH, is_media_type

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def fetched(**overrides: Any) -> FetchedItem:
    fields: dict[str, Any] = {
        "ref": ItemRef("a", "docs/a.md", "r1"),
        "source_revision": "r1",
        "content": b"alpha",
        "media_type": "text/plain",
        "title": "a",
        "path": "docs/a.md",
        "canonical_url": "https://example.invalid/items/a",
        "owner": None,
        "fetched_at": NOW,
    }
    fields.update(overrides)
    return FetchedItem(**fields)


# --- criterion 5: canonical_url ports ------------------------------------------------------------

BAD_PORTS = [
    "https://h:99999/",
    "https://h:65536/",
    "https://h:0/",
    "https://h:00/",
    "https://h:0443/",
    "https://h:080/",
    "https://h:abc/",
    "https://h:-1/",
    "https://h:+1/",
    "https://h:/",
    "https://h:\uff18\uff10/",  # fullwidth 80
    "https://h:\u0668\u0660/",  # Arabic-Indic 80
    "https://h:1:2/",
    "https://[::1]:0/",
    "https://[::1]:99999/",
    "https://[::1]x:443/",
    "https://h:" + "9" * 100 + "/",
]


@pytest.mark.parametrize("bad", BAD_PORTS)
def test_canonical_url_refuses_a_bad_port_without_the_value(bad: str) -> None:
    with pytest.raises(InvalidValue) as info:
        fetched(canonical_url=bad)
    assert "h:" not in str(info.value)
    assert bad[8:] not in str(info.value)
    assert info.value.__cause__ is None


@pytest.mark.parametrize(
    "good",
    [
        "https://h:443/",
        "https://h:65535/",
        "https://h:1/",
        "http://example.invalid:8080/a?b=c#d",
        "https://[::1]:443/a",
        "https://[::1]/a",
        "https://example.invalid/a:b",
    ],
)
def test_canonical_url_accepts_ports_from_1_to_65535(good: str) -> None:
    assert fetched(canonical_url=good).canonical_url == good


@pytest.mark.parametrize(
    "netloc",
    [
        *("h:0", "h:00", "h:0443", "h:01", "h:65536", "h:99999", "h:", "h:abc", "h:-1"),
        *("h:\uff18\uff10", "h:\u0668\u0660", "h:1:2"),
        *("[::1]:0", "[::1]:65536", "[::1]x:443", "[::1]:"),
    ],
)
def test_the_port_check_itself_refuses_what_the_url_parser_may_also_refuse(netloc: str) -> None:
    """Our own check, not only ``urlsplit(...).port``: the two guard the same values."""
    assert connector_fields._port_ok(netloc) is False


@pytest.mark.parametrize("netloc", ["h", "h:1", "h:443", "h:65535", "[::1]", "[::1]:443"])
def test_the_port_check_itself_accepts_ports_from_1_to_65535(netloc: str) -> None:
    assert connector_fields._port_ok(netloc) is True


def test_a_port_the_url_parser_cannot_read_never_leaks(monkeypatch: pytest.MonkeyPatch) -> None:
    """``urlsplit(...).port`` raising ``ValueError`` (with the value in it) is caught."""
    canary = "https://h:12345/LEAK-CANARY"

    class Parts:
        scheme, hostname, netloc = "https", "h", "h:12345"

        @property
        def port(self) -> int:
            raise ValueError(f"Port out of range: {canary}")

    monkeypatch.setattr(connector_fields, "urlsplit", lambda value: Parts())
    with pytest.raises(InvalidValue) as info:
        connector_fields.canonical_url(canary)
    assert "LEAK-CANARY" not in str(info.value)
    assert info.value.__suppress_context__


# --- criterion 6: paths --------------------------------------------------------------------------

LOOKALIKE_SLASHES = [
    *("\\", "\u2215", "\u2044", "\u29f8", "\uff0f", "\ufe68", "\uff3c"),
    *("\u2216", "\u2571", "\u27cb", "\u2f03"),  # security review N2
]

BAD_PATHS = [
    # M02-2 cases
    "",
    " ",
    "/etc/passwd",
    "../secret",
    "docs/../../x",
    "docs/./a.md",
    "./a.md",
    "docs//a.md",
    "a\x00b",
    "a\nb",
    "a\u202eb",
    "x" * 4097,
    # trailing and leading slashes
    "docs/",
    "//server/share",
    "//a",
    # backslash and look-alike slashes, anywhere
    *(f"docs{s}a.md" for s in LOOKALIKE_SLASHES),
    *(f"{s}a.md" for s in LOOKALIKE_SLASHES),
    *(f"a.md{s}" for s in LOOKALIKE_SLASHES),
    "..\\secret",
    "docs\\..\\..\\x",
    # drive letters
    "C:",
    "c:",
    "C:/Windows/x",
    "c:x.md",
    "Z:\\x",
    "C:\\Windows",
    # security review N2: dot look-alikes, blanks, invisible characters, non-NFC text
    "docs/\uff0e\uff0e/x",
    "\uff0e/a",
    "docs/\uff0e",
    "docs/\u2024\u2024/x",
    "docs/ /a",
    "docs/   /a",
    "a/\u3164/b",
    "a\u3164b",
    "a\u2028b",
    "a\u2029b",
    "a\u3000b",
    "a\u00a0b",
    "docs/e\u0301.md",
    "\u3164",
    # round 3: the structural rules also hold on the NFKC-folded form
    "C\uff1a/x",  # fullwidth colon
    "\uff23:/x",  # fullwidth letter
    "\uff43\uff1ax.md",
    "a\u2100b",  # account of: folds to a/c
    "\u2101",
    "docs/\u2105",  # care of
    "\u2106/x",
    "docs/. /x",
    "docs/.. /x",
    "docs/ ../x",
    ". ",
    "docs/.\u0301/x",
    "docs/..\u0307/x",
    "docs/.\u0307",
    "docs/\u3002\u3002/x",
    "\u3002/a",
    "docs/\uff61/x",
    "docs/\uff0e\u3002/x",
]


def refused_everywhere(bad: str) -> None:
    with pytest.raises(InvalidValue):
        ItemRef("a", bad)
    with pytest.raises(InvalidValue):
        Change("added", "a", "k", bad, "r1")
    with pytest.raises(InvalidValue):
        Change("deleted", "a", "k", bad)
    with pytest.raises(InvalidValue):
        fetched(path=bad)
    ref = ItemRef("a", "ok.md")
    object.__setattr__(ref, "path", bad)  # past ItemRef's own check: DiscoveredItem checks again
    with pytest.raises(InvalidValue):
        DiscoveredItem(ref, None, "available")


@pytest.mark.parametrize("bad", BAD_PATHS)
def test_paths_refuse_lookalikes_drive_letters_and_the_m02_2_cases(bad: str) -> None:
    refused_everywhere(bad)
    with pytest.raises(InvalidValue) as info:
        connector_fields.path(bad)
    assert bad not in str(info.value) or not bad.strip()


@pytest.mark.parametrize("slash", LOOKALIKE_SLASHES)
def test_each_lookalike_slash_alone_is_refused(slash: str) -> None:
    with pytest.raises(InvalidValue, match="looks like a slash"):
        connector_fields.path(f"a{slash}b")


@pytest.mark.parametrize("drive", ["C:", "c:", "C:x", "c:/x", "a:b.md"])
def test_a_first_segment_with_a_drive_letter_is_refused(drive: str) -> None:
    with pytest.raises(InvalidValue, match="drive letter"):
        connector_fields.path(drive)


@pytest.mark.parametrize(
    "good",
    [
        "a.md",
        "docs/a b.md",
        "wiki/Page?id=3",
        "x" * 4096,
        "\u00e5/b",
        "index",
        "docs/c:x",  # a colon after the first segment is no drive
        "ab:c",  # nor two letters before it
        "1:x",
        "docs/a/b",
        "docs/.hidden",
        "docs/a..b",
        "docs/\u00e9.md",  # NFC
        "docs/a  b.md",
        "docs/\ufb01le.md",  # a ligature folds to "file.md": checked, not required
        "docs/x\u00b2.md",  # a superscript
        "docs/\uff21.md",  # a fullwidth letter in a name
        "docs/a. b.md",
        "docs/.\u00e9",  # a dot then a letter with an accent (NFC)
        "1\uff1ax",  # folds to "1:x", which is no drive letter
    ],
)
def test_ordinary_paths_pass(good: str) -> None:
    assert connector_fields.path(good) == good
    assert ItemRef("a", good).path == good


# --- amendment M02-9 1: one media-type rule for the contract and the content store --------------

MEDIA_TYPE_TABLE: list[tuple[object, bool]] = [
    ("", False),
    ("text", False),
    ("text/plain ", False),
    (" text/plain", False),
    ("text/plain\t", False),
    ("text/\tplain", False),
    ("text/plain\n", False),
    ("text/pl\x00ain", False),
    ("text/pla\u00edn", False),
    ("text\uff0fplain", False),
    ("text/" + "x" * (MAX_MEDIA_TYPE_LENGTH - 4), False),  # 256 characters
    (b"text/plain", False),
    (None, False),
    ("text/plain", True),
    ("text/plain; charset=utf-8", True),
    ("application/vnd.example+json", True),
    ("text/" + "x" * (MAX_MEDIA_TYPE_LENGTH - 5), True),  # exactly 255 characters
]


def test_the_table_has_the_lengths_it_claims() -> None:
    assert len(str(MEDIA_TYPE_TABLE[10][0])) == 256
    assert len(str(MEDIA_TYPE_TABLE[-1][0])) == 255


def refusal_by_fetched_item(value: object) -> str | None:
    """The message ``FetchedItem`` refuses ``value`` with, or None if it accepts it."""
    try:
        fetched(media_type=value)
    except InvalidValue as error:
        return str(error)
    return None


def refusal_by_content_store(value: object) -> str | None:
    try:
        validate_media_type(value)
    except ValueError as error:
        return str(error)
    return None


def accepted_by_fetched_item(value: object) -> bool:
    return refusal_by_fetched_item(value) is None


def accepted_by_content_store(value: object) -> bool:
    return refusal_by_content_store(value) is None


@pytest.mark.parametrize(("value", "valid"), [row for row in MEDIA_TYPE_TABLE if not row[1]])
def test_media_type_refusals_are_fixed_text(value: object, valid: bool) -> None:
    for message in (refusal_by_fetched_item(value), refusal_by_content_store(value)):
        assert message == "media_type must be printable ASCII of the form type/subtype" or (
            message == "media type must be printable ASCII of the form type/subtype"
        )


@pytest.mark.parametrize(("value", "valid"), MEDIA_TYPE_TABLE)
def test_media_types_are_checked_by_one_rule(value: object, valid: bool) -> None:
    assert is_media_type(value) is valid
    assert accepted_by_fetched_item(value) is valid
    assert accepted_by_content_store(value) is valid


def test_the_contract_and_the_content_store_agree_on_every_case() -> None:
    for value, _ in MEDIA_TYPE_TABLE:
        assert accepted_by_fetched_item(value) == accepted_by_content_store(value), repr(value)


def test_a_blob_ref_uses_the_same_rule() -> None:
    with pytest.raises(ValueError, match="media type"):
        BlobRef("0" * 64, 1, "text")
    assert BlobRef("0" * 64, 1, "text/plain").media_type == "text/plain"


def test_the_fake_connectors_media_type_passes() -> None:
    assert fetched(media_type="text/plain").media_type == "text/plain"
