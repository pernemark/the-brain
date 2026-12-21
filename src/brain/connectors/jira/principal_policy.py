"""Jira principal ids: case folding, the reversible escape and the id builders (pure).

Principals (M06-5 decisions 7 and 15), ``<instance>`` being the instance key of
:mod:`brain.connectors.jira.instance`, which holds no ``/``:

- ``jira:user/<instance>/<escaped user key>``: the Jira user key, never the username; never folded;
- ``jira:group/<instance>/<escaped lower-cased name>``;
- ``jira:app/<instance>/<escaped application key>``: never folded;
- ``jira:authenticated/<instance>``: every user with access to Jira on that instance.

There is no role kind: roles are expanded to their actors. Group names are folded with
``str.lower()``, never ``casefold()`` (which would merge ``ß`` and ``ss``), once, before a group is
compared or emitted; nothing folds at match time.

The escape writes each escaped character as its UTF-8 bytes (``surrogatepass``, so a lone surrogate
is escaped, never raised) in ``%XX`` with upper-case hex. Form A escapes ``%``, ``/``, ``,``, every
character of category ``C*`` or ``Z*`` or that ``str.isspace()`` calls space, and a combining mark
at the start; it is used when the resulting principal parses. Otherwise form B escapes ``%``,
``/``, ``,`` and every character outside ``!``..``~``; its result is ASCII. Percent-decoding either
form gives back the input, so the escape is injective. An id that is still refused, or longer than
256 characters, is dropped: the builders return None and the caller marks the result inexact.
"""

from __future__ import annotations

import unicodedata

from brain.core.connector_api import InvalidPrincipal, Principal, parse_principal

NAMESPACE = "jira"
USER_KIND = "user"
GROUP_KIND = "group"
APP_KIND = "app"
AUTHENTICATED_KIND = "authenticated"
_ALWAYS = frozenset("%/,")


def fold_group_name(name: str) -> str:
    """The folded form of a Jira group name: ``str.lower()``, never ``casefold()``."""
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
    if type(instance) is not str or type(name) is not str or not instance or not name:
        return None
    prefix = f"{NAMESPACE}:{kind}/{instance}/"
    principal = _parsed(prefix + escape_a(name))
    if principal is None:
        principal = _parsed(prefix + escape_b(name))
    return principal


def user_principal(instance: str, user_key: str) -> Principal | None:
    """``jira:user/<instance>/<escaped user key>``, or None when it cannot be represented."""
    return _build(USER_KIND, instance, user_key)


def group_principal(instance: str, folded_name: str) -> Principal | None:
    """``jira:group/<instance>/<escaped folded name>``, or None when not representable.

    ``folded_name`` is already folded (:func:`fold_group_name`); it is not folded again here.
    """
    return _build(GROUP_KIND, instance, folded_name)


def app_principal(instance: str, app_key: str) -> Principal | None:
    """``jira:app/<instance>/<escaped application key>``, or None when not representable."""
    return _build(APP_KIND, instance, app_key)


def authenticated_principal(instance: str) -> Principal | None:
    """``jira:authenticated/<instance>``, or None when the instance key does not parse."""
    if type(instance) is not str or not instance:
        return None
    return _parsed(f"{NAMESPACE}:{AUTHENTICATED_KIND}/{instance}")
