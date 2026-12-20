"""Principals: the normalised, namespaced names that permission evidence is made of (spec 5).

A principal is exactly ``public`` or ``<namespace>:<kind>/<id>``. Namespace and kind match
``[a-z][a-z0-9-]{0,31}`` (ASCII only). The id is 1 to 256 characters, already in NFC, with no
comma and no character of Unicode general category ``C*`` (controls, C1 controls, format
characters such as zero-width ones, surrogates, private use, unassigned) or ``Z*`` (any space,
line or paragraph separator), no invisible character outside those categories (the
default-ignorable variation selectors, combining grapheme joiner and Hangul fillers, the braille
blank), and an id does not start with a combining mark (so it is never made only of marks).
Anything else raises :class:`InvalidPrincipal`.

Nothing is rewritten: input that is not already in the canonical form is refused, never
normalised, case-folded or trimmed into a match, so a look-alike (``PUBLIC``, ``public`` with a
Cyrillic letter, ``public`` in NFD) can never become ``public``. Two principals are equal only
when their strings are equal.

``public`` is only the bare token: the namespace ``public`` is refused, so nothing of the form
``public:<kind>/<id>`` exists. The namespaces in :data:`RESERVED_NAMESPACES` are the platform's
own (``service`` for service identities, ``user`` for people); connectors may not use them
(``brain.core.connector_api`` enforces that), but the grammar itself accepts ``service:`` and
``user:`` principals for the core.

Error messages are fixed text: they never carry the rejected value.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

PUBLIC = "public"
# `public` is the bare token; `service` and `user` belong to the platform (M03-1).
RESERVED_NAMESPACES = frozenset({PUBLIC, "service", "user"})
MAX_NAME_LENGTH = 32
MAX_ID_LENGTH = 256
# namespace ":" kind "/" id
MAX_LENGTH = MAX_NAME_LENGTH + 1 + MAX_NAME_LENGTH + 1 + MAX_ID_LENGTH

# A literal ASCII class: `re` never lets a non-ASCII letter match `[a-z]`.
_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")
_REFUSED_CATEGORY_CLASSES = ("C", "Z")
# Invisible or blank-looking characters whose category is not C* or Z*: U+034F combining grapheme
# joiner, Hangul fillers, Khmer inherent vowels, Mongolian variation selectors, the braille blank,
# variation selectors (and their supplement).
_INVISIBLE = frozenset(
    {
        0x034F,
        0x115F,
        0x1160,
        0x17B4,
        0x17B5,
        0x2800,
        0x3164,
        0xFFA0,
        *range(0x180B, 0x1810),
        *range(0xFE00, 0xFE10),
        *range(0xE0100, 0xE01F0),
    }
)


class InvalidPrincipal(ValueError):
    """A value is not a principal. The message is fixed text and never contains the value."""


def is_name(value: str) -> bool:
    """True when ``value`` is a valid namespace or kind (``[a-z][a-z0-9-]{0,31}``, ASCII)."""
    return type(value) is str and _NAME.fullmatch(value) is not None


def _check_characters(value: str) -> None:
    for char in value:
        # Every code point is classified, lone surrogates (`Cs`) included, before anything
        # encodes the string: a surrogate is refused here, never a bare UnicodeEncodeError.
        if (
            unicodedata.category(char)[0] in _REFUSED_CATEGORY_CLASSES
            or char.isspace()
            or ord(char) in _INVISIBLE
        ):
            raise InvalidPrincipal(
                "a principal contains a control, format, unassigned, space or invisible character"
            )
        if char == ",":
            raise InvalidPrincipal("a principal contains a comma")
    if not unicodedata.is_normalized("NFC", value):
        raise InvalidPrincipal("a principal is not in Unicode NFC")


def _split(value: object) -> tuple[str, str | None, str | None]:
    if type(value) is not str:
        raise InvalidPrincipal("a principal must be a string")
    if not value or len(value) > MAX_LENGTH:
        raise InvalidPrincipal("a principal is empty or too long")
    _check_characters(value)
    if value == PUBLIC:
        return PUBLIC, None, None
    namespace, colon, rest = value.partition(":")
    kind, slash, ident = rest.partition("/")
    if not colon or not slash or not is_name(namespace) or not is_name(kind):
        raise InvalidPrincipal("a principal is not public or namespace:kind/id")
    if namespace == PUBLIC:
        raise InvalidPrincipal("public is a bare principal, not a namespace")
    if not 1 <= len(ident) <= MAX_ID_LENGTH:
        raise InvalidPrincipal("a principal id must be 1 to 256 characters")
    if unicodedata.category(ident[0])[0] == "M":
        raise InvalidPrincipal("a principal id starts with a combining mark")
    return namespace, kind, ident


@dataclass(frozen=True)
class Principal:
    """A valid principal. Constructing one validates it, so an invalid one cannot exist.

    ``namespace`` is ``public`` for the public principal, whose ``kind`` and ``id`` are None.
    ``repr`` names the namespace only: principal ids stay out of logs and tracebacks.
    """

    value: str
    namespace: str = field(init=False, compare=False)
    kind: str | None = field(init=False, compare=False)
    id: str | None = field(init=False, compare=False)

    def __post_init__(self) -> None:
        namespace, kind, ident = _split(self.value)
        object.__setattr__(self, "namespace", namespace)
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "id", ident)

    @property
    def is_public(self) -> bool:
        return self.value == PUBLIC

    def __str__(self) -> str:
        return self.value

    def __repr__(self) -> str:
        return f"<Principal {self.namespace}>"


def parse_principal(value: str) -> Principal:
    """Return the :class:`Principal` for ``value``; raise :class:`InvalidPrincipal` otherwise."""
    return Principal(value)
