"""Confluence principal ids: case folding, the reversible escape and the id builders (pure).

Principals (M06-1 decisions 5 to 7):

- users: ``confluence:user/<instance>/<escaped userKey>``; the ``userKey`` is never folded;
- groups: ``confluence:group/<instance>/<escaped lower-cased name>``.

``<instance>`` is the instance key of :mod:`brain.connectors.confluence.instance`: it holds no
``/``, so the first ``/`` of an id ends the instance and every name stays inside the escaped id.

Group names are folded with ``str.lower()`` (Unicode default lower case, as Confluence's
``toLowerCase``), never ``casefold()``, which would merge ``ß`` and ``ss``. Folding is part of the
id's definition and happens once, here, before a group is compared or emitted; nothing folds at
match time.

The escape writes each escaped character as its UTF-8 bytes (``surrogatepass``, so a lone surrogate
is escaped, never raised) in ``%XX`` with upper-case hex. Form A escapes ``%``, ``/``, ``,``, every
character of category ``C*`` or ``Z*`` or that ``str.isspace()`` calls space, and a combining mark
at the start. When the resulting principal does not parse (a non-NFC name, an invisible character
the grammar refuses), form B escapes ``%``, ``/``, ``,`` and every character outside
``!``..``~``; its result is ASCII. Percent-decoding either form gives back the folded name or
key, so the escape is injective. An id that is still refused or longer than 256 characters is
dropped: the builders return None and the caller marks the result inexact.
"""

from __future__ import annotations

import unicodedata

from brain.core.connector_api import InvalidPrincipal, Principal, parse_principal

NAMESPACE = "confluence"
USER_KIND = "user"
GROUP_KIND = "group"
_ALWAYS = frozenset("%/,")


def fold_group_name(name: str) -> str:
    """The folded form of a Confluence group name: ``str.lower()``, never ``casefold()``."""
    return name.lower()


def _percent(char: str) -> str:
    return "".join(f"%{byte:02X}" for byte in char.encode("utf-8", "surrogatepass"))


def _needs_a(char: str, first: bool) -> bool:
    category = unicodedata.category(char)
    return (
        char in _ALWAYS
        or category[0] in ("C", "Z")
        or char.isspace()
        or (first and category[0] == "M")
    )


def _needs_b(char: str) -> bool:
    return char in _ALWAYS or not "!" <= char <= "~"


def escape_a(text: str) -> str:
    """Form A of the escape (see the module docstring)."""
    return "".join(
        _percent(char) if _needs_a(char, index == 0) else char for index, char in enumerate(text)
    )


def escape_b(text: str) -> str:
    """Form B of the escape: ASCII only."""
    return "".join(_percent(char) if _needs_b(char) else char for char in text)


def _parsed(value: str) -> Principal | None:
    try:
        return parse_principal(value)
    except InvalidPrincipal:
        return None


def _build(kind: str, instance: str, name: str) -> Principal | None:
    if not name:
        return None
    prefix = f"{NAMESPACE}:{kind}/{instance}/"
    principal = _parsed(prefix + escape_a(name))
    if principal is None:
        principal = _parsed(prefix + escape_b(name))
    return principal


def user_principal(instance: str, user_key: str) -> Principal | None:
    """``confluence:user/<instance>/<escaped userKey>``, or None when it cannot be represented."""
    return _build(USER_KIND, instance, user_key)


def group_principal(instance: str, folded_name: str) -> Principal | None:
    """``confluence:group/<instance>/<escaped folded name>``, or None when not representable.

    ``folded_name`` is already folded (:func:`fold_group_name`); it is not folded again here.
    """
    return _build(GROUP_KIND, instance, folded_name)
