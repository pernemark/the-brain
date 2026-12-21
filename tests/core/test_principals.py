"""``brain.core.principals`` (M02-2 criterion 4, amendment 2): the grammar, exactly.

Every value here is synthetic. A refused value never appears in the error message.
"""

from __future__ import annotations

import unicodedata

import pytest

from brain.core.principals import (
    MAX_ID_LENGTH,
    PUBLIC,
    RESERVED_NAMESPACES,
    InvalidPrincipal,
    Principal,
    is_name,
    parse_principal,
)

VALID = [
    "public",
    "github:team/x",
    "confluence:group/y",
    "fs:gid/1000",
    "a:b/c",
    "web-1:site-x/some/path:with:colons",
    "github:team/Team-1",
    "fake:group/" + "x" * MAX_ID_LENGTH,
    "x" * 32 + ":" + "k" * 32 + "/id",
    "fake:user/åsa",  # NFC, a letter outside ASCII is fine in an id
    "service:indexer/x",  # the grammar accepts platform namespaces; connectors may not use them
    "user:id/x",
    "github:team/public",
    "github:team/x\u0301",  # NFC-stable: a mark after a base letter with no precomposed form
]

ATTACKS = [
    "PUBLIC",
    "Public",
    " public",
    "public ",
    "public\n",
    "\npublic",
    "public\t",
    "github:team/x,public",
    "public,github:team/x",
    "github:team/",
    ":team/x",
    "github:/x",
    "github:team",
    "github",
    "github team/x",
    "\u0440ublic",  # Cyrillic er, a look-alike of "public"
    "publ\u0456c",  # Cyrillic i
    "\uff50ublic",  # fullwidth p
    unicodedata.normalize("NFD", "fake:user/åsa"),
    "x" * 10_000,
    "fake:group/" + "x" * (MAX_ID_LENGTH + 1),
    "a" * 33 + ":team/x",
    "github:" + "k" * 33 + "/x",
    "github:team/a\u200bb",  # zero-width space
    "github:team/a\u200cb",
    "github:team/a\u200db",
    "github:team/a\u2060b",
    "github:team/a\ufeffb",
    "github:team/a\x85b",  # C1 next line
    "github:team/a\x9fb",
    "github:team/a\u2028b",  # line separator
    "github:team/a\u2029b",  # paragraph separator
    "github:team/a\ud800b",  # lone surrogate
    "github:team/\ud800",
    "\ud800",
    "github:team/a\ue000b",  # private use
    "github:team/a\U000e0001b",  # format (language tag)
    "github:team/a\u0378b",  # unassigned
    "github:team/a\x00b",
    "github:team/a\x7fb",
    "github:team/a\u00a0b",  # no-break space
    "github:team/a\u3000b",  # ideographic space
    "group/Team 1",
    "confluence:group/Team 1",
    "Github:team/x",
    "github:Team/x",
    "1github:team/x",
    "-github:team/x",
    "git_hub:team/x",
    "gith\u00fcb:team/x",
    "public:team/x",
    "",
    " ",
    "github:team/a\ufe0fb",  # variation selector
    "github:team/\ufe0f",
    "github:team/a\u034fb",  # combining grapheme joiner
    "github:team/\u3164",  # Hangul filler
    "github:team/a\u115fb",
    "github:team/a\u1160b",
    "github:team/a\uffa0b",  # halfwidth Hangul filler
    "github:team/\u2800",  # braille blank
    "github:team/a\u180bb",  # Mongolian variation selector
    "github:team/a\U000e0100b",  # variation selector supplement
    "github:team/\u0301",  # an id that is only a combining mark
    "github:team/\u0301x",  # an id starting with one
    "github:team/\u20dd",  # enclosing mark (Me)
    "github:team/\u0903",  # spacing mark (Mc)
]


@pytest.mark.parametrize("value", VALID)
def test_valid_principals_parse_to_themselves(value: str) -> None:
    principal = parse_principal(value)
    assert str(principal) == value
    assert principal.value == value
    assert principal == Principal(value)
    assert hash(principal) == hash(Principal(value))


def test_public_is_the_bare_token() -> None:
    principal = parse_principal(PUBLIC)
    assert principal.is_public
    assert (principal.namespace, principal.kind, principal.id) == ("public", None, None)
    assert not parse_principal("github:team/public").is_public


def test_components_are_split_at_the_first_colon_and_slash() -> None:
    principal = parse_principal("web-1:site-x/some/path:with:colons")
    assert (principal.namespace, principal.kind, principal.id) == (
        "web-1",
        "site-x",
        "some/path:with:colons",
    )


@pytest.mark.parametrize("value", ATTACKS)
def test_attacks_are_refused_with_invalid_principal(value: str) -> None:
    with pytest.raises(InvalidPrincipal) as info:
        parse_principal(value)
    if value.strip():
        assert value not in str(info.value)
    assert info.value.__cause__ is None


@pytest.mark.parametrize("value", [None, 42, b"public", ["public"], object()])
def test_a_value_that_is_not_a_string_is_refused(value: object) -> None:
    with pytest.raises(InvalidPrincipal):
        parse_principal(value)  # type: ignore[arg-type]


def test_a_str_subclass_is_refused() -> None:
    class Sneaky(str):
        def __eq__(self, other: object) -> bool:
            return True

        __hash__ = str.__hash__

    with pytest.raises(InvalidPrincipal):
        parse_principal(Sneaky("public"))


def test_an_overlong_value_is_refused_before_its_characters_are_read() -> None:
    with pytest.raises(InvalidPrincipal, match="too long"):
        parse_principal("fake:group/" + "x" * 10_000 + ",")


def test_a_lone_surrogate_raises_invalid_principal_never_a_unicode_error() -> None:
    try:
        parse_principal("fake:group/\udfff")
    except InvalidPrincipal:
        pass
    else:  # pragma: no cover
        pytest.fail("a lone surrogate was accepted")


def test_nothing_is_normalised_into_a_match() -> None:
    for value in ("PUBLIC", "\u0440ublic", "pub\u200blic", unicodedata.normalize("NFD", "\u00e5")):
        with pytest.raises(InvalidPrincipal):
            parse_principal(value)


def test_ids_that_differ_only_in_case_are_different_principals() -> None:
    assert parse_principal("github:team/X") != parse_principal("github:team/x")


def test_repr_names_the_namespace_only() -> None:
    principal = parse_principal("github:team/sentinel-id-4b1c")
    assert "sentinel-id-4b1c" not in repr(principal)
    assert "github" in repr(principal)


def test_a_principal_cannot_be_built_invalid() -> None:
    with pytest.raises(InvalidPrincipal):
        Principal("github:team/x,public")


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("github", True),
        ("a", True),
        ("a" * 32, True),
        ("a" * 33, False),
        ("A", False),
        ("", False),
        ("1a", False),
        ("a_b", False),
        ("a-b", True),
        ("\u0430", False),
    ],
)
def test_is_name(value: str, ok: bool) -> None:
    assert is_name(value) is ok


def test_reserved_namespaces() -> None:
    assert frozenset({"public", "service", "user"}) == RESERVED_NAMESPACES
