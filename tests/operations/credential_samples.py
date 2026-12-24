"""Synthetic tokens in the common shapes, made from a fixed seed (M12-40). None is a real
credential, and none has a vendor's prefix or checksum."""

from __future__ import annotations

import random
import string
from uuid import UUID

HEX = "0123456789abcdef"
LOWER_DIGITS = string.ascii_lowercase + string.digits
MIXED = string.ascii_letters + string.digits
BASE64URL = MIXED + "-_"
SEED = 20261224


def text(rng: random.Random, alphabet: str, length: int) -> str:
    return "".join(rng.choices(alphabet, k=length))


def _made() -> dict[str, str]:
    rng = random.Random(SEED)
    return {
        "hex": text(rng, HEX, 40),
        "mixed 24": text(rng, MIXED, 24),
        "mixed 36": text(rng, MIXED, 36),
        "prefix and _": f"tkn_{text(rng, MIXED, 36)}",
        "prefix and -": f"tkn-{text(rng, MIXED, 24)}",
        "three parts": ".".join("x" + text(rng, BASE64URL, n) for n in (35, 80, 42))[:128],
        "short three parts": ".".join("x" + text(rng, MIXED, n) for n in (9, 12, 9)),
        "uuid": str(UUID(int=rng.getrandbits(128), version=4)),
        "digits": text(rng, string.digits, 20),
    }


TOKENS = _made()
# A valid field of `console:<field>`: 40 hexadecimal digits that begin with a letter.
FIELD_TOKEN = "c" + text(random.Random(SEED + 1), HEX, 39)

WORDS_63 = "the_token_of_the_team_wiki_that_the_platform_reads_every_night_"[:62] + "x"
WORDS_64 = WORDS_63 + "y"
