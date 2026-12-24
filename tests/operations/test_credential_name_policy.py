"""Which names of a secret look like a credential, pure (M12-40 criteria 1 and 2)."""

from __future__ import annotations

import random
from uuid import UUID

import pytest

from brain.core.secret_names_policy import is_secret_name
from brain.core.source_secret_names_policy import is_field, source_secret_name
from brain.operations.credential_name_policy import credential_refusal, looks_like_credential
from tests.operations.credential_samples import (
    BASE64URL,
    FIELD_TOKEN,
    HEX,
    LOWER_DIGITS,
    MIXED,
    SEED,
    TOKENS,
    WORDS_63,
    WORDS_64,
    text,
)

SOURCE = UUID("0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d")
WHERE = "config.sites[0].token_ref"
UUID_NAME = "abcdef01-2345-4678-9abc-def012345678"
THREE_CLASSES = "aB1_" * 5

NAMES = [
    "team_wiki_token",
    "jira.eu-2",
    "wiki-token-2026",
    "github_app_private_key",
    "TEAM_WIKI_TOKEN",
    WORDS_63,
]
# Each limit at its value and one beside it.
REFUSED = {
    "a part of 16 with a digit": "a" * 15 + "1",
    "a part of 16 in both cases": "a" * 15 + "B",
    "a part of 16 digits": "1" * 16,
    "the last part": "wiki-" + "a" * 15 + "1",
    "a part in the middle": "wiki." + "A" * 15 + "1" + ".x",
    "three classes in 20": THREE_CLASSES[:20],
    "65 characters": "a" * 65,
    "65 characters of short words": ("word_" * 13)[:64] + "s",
    "a UUID": UUID_NAME,
    "a UUID in upper case": UUID_NAME.upper(),
    "the example of the work file": "confluenceProductionToken",
    "a digit in a long part": "sharepointonline2_token",
}
ACCEPTED = {
    "a part of 15 with a digit": "a" * 14 + "1",
    "a part of 15 in both cases": "a" * 14 + "B",
    "15 digits": "1" * 15,
    "a long part of one case": "a" * 64,
    "a long part of the other case": "A" * 64,
    "three classes in 19": THREE_CLASSES[:19],
    "no digit in 20": "aB_" * 7,
    "no upper case in 20": "ab1_" * 5,
    "no lower case in 20": "AB1_" * 5,
    "64 characters of short words": ("word_" * 13)[:64],
    "a UUID that lacks a digit": UUID_NAME[:-1],
    "a UUID with one digit more": UUID_NAME + "0",
    "a UUID with another letter": UUID_NAME.replace("f", "g"),
}


@pytest.mark.parametrize("kind", TOKENS)
def test_a_token_is_refused(kind: str) -> None:
    assert is_secret_name(TOKENS[kind])  # the control: the catalog takes it for a name
    assert looks_like_credential(TOKENS[kind])


@pytest.mark.parametrize("name", NAMES)
def test_the_name_of_a_file_is_accepted(name: str) -> None:
    assert not looks_like_credential(name)


def test_each_limit_at_its_value_and_beside_it() -> None:
    assert len(WORDS_63) == 63
    assert len(WORDS_64) == 64
    assert {kind: looks_like_credential(name) for kind, name in REFUSED.items()} == dict.fromkeys(
        REFUSED, True
    )
    assert {kind: looks_like_credential(name) for kind, name in ACCEPTED.items()} == dict.fromkeys(
        ACCEPTED, False
    )
    assert [
        name for name in (*REFUSED.values(), *ACCEPTED.values()) if not is_secret_name(name)
    ] == []


def test_of_an_own_name_the_field_alone_is_judged() -> None:
    def refusal(field: str) -> str | None:
        return credential_refusal(source_secret_name(SOURCE, field), WHERE, SOURCE)

    for field in ("api_token", "token", "a" * 15, "a" * 64, WORDS_64):
        assert refusal(field) is None, field
    for field in (FIELD_TOKEN, "a" * 15 + "1", "sharepointonline2_token"):
        assert is_field(field)
        assert refusal(field) is not None, field
    # Another source's name has no field of this source: it is judged whole, as any name.
    assert credential_refusal(source_secret_name(SOURCE, "token"), WHERE, None) is not None


def test_the_text_holds_the_place_only() -> None:
    texts = {credential_refusal(name, WHERE, SOURCE) for name in TOKENS.values()}
    texts.add(credential_refusal(source_secret_name(SOURCE, FIELD_TOKEN), WHERE, SOURCE))
    assert len(texts) == 1
    (said,) = texts
    assert said is not None
    assert f"`{WHERE}`" in said
    assert "`console:<field>`" in said
    assert "the settings were not saved" in said
    assert "rotate the credential at its source" in said
    assert "stored" not in said  # the settings may have held it before
    assert credential_refusal("team_wiki_token", WHERE, SOURCE) is None


@pytest.mark.parametrize(
    ("alphabet", "length"),
    [(LOWER_DIGITS, 32), (HEX, 40), (MIXED, 24), (BASE64URL, 43)],
    ids=["32 of a-z0-9", "40 of 0-9a-f", "24 of A-Za-z0-9", "43 of base64url"],
)
def test_at_least_99_in_100_random_tokens_are_refused(alphabet: str, length: int) -> None:
    rng = random.Random(SEED)
    made = (text(rng, alphabet, length) for _ in range(10_000))
    names = [each for each in made if is_secret_name(each)]
    refused = sum(looks_like_credential(name) for name in names)
    print(f"{length} of {len(alphabet)} characters: {refused} of {len(names)} names are refused")
    assert len(names) > 9_000
    assert refused >= 0.99 * len(names)
