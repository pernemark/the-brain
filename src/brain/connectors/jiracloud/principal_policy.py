"""Jira Cloud principal ids: the reversible escape and the id builders (M06-11 decision 2). Pure.

``<instance>`` is the instance key of :mod:`brain.connectors.jiracloud.instance`, which holds no
``/``:

- ``jiracloud:user/<instance>/<escaped accountId>``;
- ``jiracloud:group/<instance>/<escaped group id>``;
- ``jiracloud:app/<instance>/<escaped application key>``;
- ``jiracloud:authenticated/<instance>``: every user with access to Jira on that site.

Nothing is folded: ids are compared as they are written, and no name, e-mail address or display
name is ever part of one. An empty id and the text ``unknown`` build no principal.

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

from brain.connectors.jiracloud.value_check import usable
from brain.core.connector_api import InvalidPrincipal, Principal, parse_principal

NAMESPACE = "jiracloud"
USER_KIND = "user"
GROUP_KIND = "group"
APP_KIND = "app"
AUTHENTICATED_KIND = "authenticated"
_ALWAYS = frozenset("%/,")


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
    if type(instance) is not str or type(name) is not str or not instance or not usable(name):
        return None
    prefix = f"{NAMESPACE}:{kind}/{instance}/"
    principal = _parsed(prefix + escape_a(name))
    if principal is None:
        principal = _parsed(prefix + escape_b(name))
    return principal


def user_principal(instance: str, account_id: str) -> Principal | None:
    """``jiracloud:user/<instance>/<escaped accountId>``, or None when not representable."""
    return _build(USER_KIND, instance, account_id)


def group_principal(instance: str, group_id: str) -> Principal | None:
    """``jiracloud:group/<instance>/<escaped group id>``, or None when not representable."""
    return _build(GROUP_KIND, instance, group_id)


def app_principal(instance: str, app_key: str) -> Principal | None:
    """``jiracloud:app/<instance>/<escaped application key>``, or None when not representable."""
    return _build(APP_KIND, instance, app_key)


def authenticated_principal(instance: str) -> Principal | None:
    """``jiracloud:authenticated/<instance>``, or None when the instance key does not parse."""
    if type(instance) is not str or not instance:
        return None
    return _parsed(f"{NAMESPACE}:{AUTHENTICATED_KIND}/{instance}")
