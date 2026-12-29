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

Principal ids are unique across all instances of one connector type: two sources of the same
type never produce the same principal for different groups or users. An id carries the scope that
makes it unique (an organisation prefix for a code-hosting team, ``github:team/<org>/<team>``, or
a server-scoped group for a file share, ``fs:gid/<server>/<gid>``); each connector item defines
its own id shapes. Each namespace belongs to one connector type (the M02-2 registry), so where one
directory group grants access in two source systems, a mapping provider maps it to one principal
in each namespace; no namespace is shared to save a mapping entry.

A :class:`Subject` is who a caller is in principal terms: a service identity or a user, with its
own platform principal (``service:name/<name>`` or ``user:id/<id>``) always among its principals
and ``public`` never among them. A subject holding only its own principal is valid; it is
entitled to nothing but what ``brain.permissions`` finds ``public``. Whether a subject may see an
item is decided only in ``brain.permissions``.

Error messages are fixed text: they never carry the rejected value.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from typing import Literal

from brain.core.exact_types import is_exactly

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
INVISIBLE_CODE_POINTS = frozenset(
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


def in_both(held: Collection[str], read: Collection[str]) -> set[str]:
    """Those whom two sets of names both name (``docs/work/M12-100.md`` decision 4 a). Whole
    strings, with no meaning, but for ``public``, which names everybody: in the other set, all are
    in both. ``catalog.evidence_values.lacks_a_principal`` keeps ``public`` a string, since it only
    saves a question or asks one too many; what is recorded comes from here alone. A pure function
    on two sets of names, which says nothing about a caller."""
    if PUBLIC in read:
        return set(held)
    if PUBLIC in held:
        return set(read)
    return set(held) & set(read)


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
            or ord(char) in INVISIBLE_CODE_POINTS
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


SERVICE_NAMESPACE = "service"
USER_NAMESPACE = "user"
SubjectKind = Literal["service", "user"]


def own_principal(kind: str, identity: str) -> Principal:
    """The platform principal of a subject: ``service:name/<identity>`` or ``user:id/<identity>``.

    A service name is a name (``[a-z][a-z0-9-]{0,31}``, ASCII); a user identity is any valid
    principal id. Nothing is normalised: an identity that does not fit is refused.
    """
    if type(identity) is not str or type(kind) is not str:
        raise InvalidPrincipal("a subject kind and identity must be strings")
    if kind == SERVICE_NAMESPACE:
        if not is_name(identity):
            raise InvalidPrincipal("a service identity name is not a valid name")
        return Principal(f"{SERVICE_NAMESPACE}:name/{identity}")
    if kind == USER_NAMESPACE:
        return Principal(f"{USER_NAMESPACE}:id/{identity}")
    raise InvalidPrincipal("a subject kind is service or user")


def _subject_principal(value: object, own: Principal) -> Principal:
    if type(value) is not Principal:
        raise InvalidPrincipal("a subject's principals must be Principal values")
    # Parsed again from its string: the fields of a given Principal could have been altered.
    principal = Principal(value.value)
    if principal.is_public:
        raise InvalidPrincipal("a subject never holds public: public items need no principal")
    if principal.namespace in RESERVED_NAMESPACES and principal != own:
        raise InvalidPrincipal("a subject holds no platform principal but its own")
    return principal


@dataclass(frozen=True, init=False)
class Subject:
    """Who a caller is in principal terms. ``repr`` hides the identity and the principals.

    The constructor adds the subject's own principal and never adds ``public``. Refused
    (:class:`InvalidPrincipal`, fixed text): a kind other than ``service`` or ``user``, an identity
    that does not form a valid own principal, a principal given as a string or other non-
    ``Principal`` value, ``public``, and a ``service:`` or ``user:`` principal other than the
    subject's own (a user can never hold a service identity's principal, nor the reverse).
    """

    kind: SubjectKind
    identity: str
    principals: frozenset[Principal]

    def __init__(self, kind: SubjectKind, identity: str, principals: Iterable[Principal]) -> None:
        own = own_principal(kind, identity)
        if not is_exactly(principals, frozenset, set, tuple, list):  # never an ABC isinstance
            raise InvalidPrincipal("a subject's principals must be a collection of principals")
        held = frozenset(_subject_principal(value, own) for value in principals) | {own}
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "identity", identity)
        object.__setattr__(self, "principals", held)

    @property
    def own_principal(self) -> Principal:
        return own_principal(self.kind, self.identity)

    def __repr__(self) -> str:
        return f"<Subject {self.kind} {len(self.principals)} principals>"
