"""The one predicate for connector text (``docs/work/M02-15.md`` criteria 1, 2 and 9).

``text_policy.text_ok`` refuses NUL, lone and paired surrogate code points, anything but exactly
``str``, and text over its byte bound; every other check of these properties calls it (patched
here, a copy would not see the patch). Synthetic values only.
"""

from __future__ import annotations

import random

import pytest

from brain.core import connector_api, connector_fields, coverage_policy, principals, text_policy
from brain.core.catalog import assets
from brain.core.catalog.errors import InvalidInput
from brain.core.catalog.revisions import RevisionInput
from brain.core.connector_errors import InvalidValue
from brain.core.text_policy import MAX_KEY_BYTES, REFUSED_PREFIX, replacement_key, text_ok

MARKER = "ZZ-REFUSED"


class Sub(str):
    pass


@pytest.mark.parametrize(
    "value",
    [
        "a\x00b",
        "a" + chr(0xD800) + "b",  # a lone high surrogate
        "a" + chr(0xDC00) + "b",  # a lone low surrogate
        chr(0xD83D) + chr(0xDE00),  # a surrogate pair as two code points (not one character)
        Sub("abc"),
        b"abc",
        None,
        3,
    ],
    ids=["nul", "high-surrogate", "low-surrogate", "pair", "str-subclass", "bytes", "none", "int"],
)
def test_the_predicate_refuses(value: object) -> None:
    assert not text_ok(value, MAX_KEY_BYTES)


@pytest.mark.parametrize("char", ["a", "\U0001f600"], ids=["1-byte", "4-byte"])
def test_the_bound_is_in_bytes_and_inclusive(char: str) -> None:
    width = len(char.encode("utf-8"))
    at_bound = char * (MAX_KEY_BYTES // width)
    assert len(at_bound.encode("utf-8")) == MAX_KEY_BYTES
    assert text_ok(at_bound, MAX_KEY_BYTES)
    assert not text_ok(at_bound + "a", MAX_KEY_BYTES)  # one byte over


def test_512_four_byte_characters_pass_2048_and_one_more_byte_does_not() -> None:
    """Mutation (5), count characters: 513 characters would pass a character bound of 2048."""
    value = "\U0001f600" * 512
    assert text_ok(value, 2048)
    assert not text_ok(value + "a", 2048)
    assert text_ok("", 0)
    assert text_ok("\u00e9", 2)  # a 2-byte character
    assert not text_ok("\u00e9", 1)


def test_the_bounds_are_the_work_files() -> None:
    assert text_policy.MAX_KEY_BYTES == 2048
    assert text_policy.MAX_TITLE_BYTES == 4096
    assert text_policy.MAX_OWNER_BYTES == 1024
    assert text_policy.MAX_CHECKPOINT_BYTES == 4 * 4096
    assert text_policy.MAX_PATH_BYTES == 4 * connector_fields.MAX_PATH_LENGTH
    assert text_policy.MAX_URL_BYTES == 4 * connector_fields.MAX_URL_LENGTH
    assert text_policy.MAX_REASON_BYTES == 4 * coverage_policy.MAX_REASON_CHARS


def test_connector_api_re_exports_the_one_predicate_and_its_bounds() -> None:
    assert connector_api.text_ok is text_policy.text_ok
    for name in (
        "MAX_KEY_BYTES",
        "MAX_TITLE_BYTES",
        "MAX_OWNER_BYTES",
        "MAX_CHECKPOINT_BYTES",
        "MAX_PATH_BYTES",
        "MAX_URL_BYTES",
        "MAX_REASON_BYTES",
        "REFUSED_PREFIX",
    ):
        assert getattr(connector_api, name) == getattr(text_policy, name)
        assert name in connector_api.__all__
    for core_only in ("RefusedChange", "RefusedItem", "CheckedBatch", "replacement_key"):
        assert not hasattr(connector_api, core_only)  # connectors cannot construct refusals


# --- replacement keys (criterion 4 a; PR #140 reviews) --------------------------------------------


def test_a_replacement_key_is_derived_from_the_kind_and_the_refused_key() -> None:
    key = replacement_key("changed", "k\x00ey", "7", 3)
    assert key.startswith(REFUSED_PREFIX)
    assert len(key) == len(REFUSED_PREFIX) + 64
    assert "\x00" not in key
    assert key == replacement_key("changed", "k\x00ey", "other checkpoint", 9)  # str: key only
    assert key != replacement_key("changed", "k\x00ez", "7", 3)
    # The kind is in the digest: one bad key reused for a changed and a later deleted gives two.
    assert key != replacement_key("deleted", "k\x00ey", "7", 3)
    surrogate = replacement_key("changed", "\ud800", "7", 3)  # encodes with surrogatepass
    assert surrogate != replacement_key("changed", "\ud801", "7", 3)
    assert text_ok(key, MAX_KEY_BYTES)


def test_a_key_that_is_not_exactly_str_is_derived_from_the_checkpoint_and_position() -> None:
    first = replacement_key("changed", None, "7", 3)
    assert first == replacement_key("changed", 5, "7", 3)
    assert first == replacement_key("changed", Sub("x"), "7", 3)
    assert first != replacement_key("changed", None, "8", 3)
    assert first != replacement_key("changed", None, "7", 4)
    assert first != replacement_key("deleted", None, "7", 3)


# --- principals need no copy (criterion 2) ------------------------------------------------------


def _accepted(value: str) -> bool:
    try:
        principals.parse_principal(value)
    except principals.InvalidPrincipal:
        return False
    return True


def test_every_principal_the_grammar_accepts_passes_the_predicate() -> None:
    bound = 4 * principals.MAX_LENGTH
    accepted = 0
    for code_point in range(0x110000):  # every code point, in the identifier
        candidate = f"fake:group/a{chr(code_point)}b"
        if _accepted(candidate):
            accepted += 1
            assert text_ok(candidate, bound), hex(code_point)
    assert accepted > 1000
    rng = random.Random(1502)
    for _ in range(2000):  # long identifiers of random accepted characters
        ident = "".join(chr(rng.randrange(0x20, 0x30000)) for _ in range(principals.MAX_ID_LENGTH))
        candidate = f"fake:group/{ident}"
        if _accepted(candidate):
            assert text_ok(candidate, bound)


# --- one predicate: every call site sees a patch of text_policy.text_ok -------------------------


@pytest.fixture
def patched(monkeypatch: pytest.MonkeyPatch) -> None:
    original = text_policy.text_ok

    def refusing_marker(value: object, max_bytes: int) -> bool:
        return original(value, max_bytes) and not (type(value) is str and MARKER in value)

    monkeypatch.setattr(text_policy, "text_ok", refusing_marker)


@pytest.mark.usefixtures("patched")
def test_the_value_rules_and_reasons_call_the_one_predicate() -> None:
    """Mutation (8), an inline copy at one call site: that site no longer sees the patch."""
    assert not coverage_policy.reason_ok(f"a{MARKER}")
    assert coverage_policy.reason_ok("a")
    with pytest.raises(InvalidValue):
        connector_fields.path(f"docs/{MARKER}")
    with pytest.raises(InvalidValue):
        connector_fields.canonical_url(f"https://example.invalid/{MARKER}")


@pytest.mark.usefixtures("patched")
@pytest.mark.parametrize(
    "field",
    ["external_id", "change_key", "path", "title", "canonical_url", "source_revision"],
)
def test_the_catalog_change_calls_the_one_predicate(field: str) -> None:
    from uuid import uuid4

    values: dict[str, object] = {
        "path": "a.txt",
        "title": "t",
        "canonical_url": "https://x.invalid",
    }
    values[field] = MARKER
    external_id = values.pop("external_id", "a")
    change_key = values.pop("change_key", "k")
    with pytest.raises(InvalidInput):
        assets.Change(uuid4(), external_id, "changed", change_key, **values)  # type: ignore[arg-type]


@pytest.mark.usefixtures("patched")
@pytest.mark.parametrize("field", ["source_revision", "owner", "canonical_url"])
def test_the_revision_input_calls_the_one_predicate(field: str) -> None:
    values: dict[str, object] = {"source_revision": "r1", "reason": "x"}
    values[field] = MARKER
    with pytest.raises(InvalidInput):
        RevisionInput(crawl_status="failed", **values)  # type: ignore[arg-type]
