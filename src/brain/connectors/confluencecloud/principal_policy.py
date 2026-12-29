"""Confluence Cloud principal ids: the reversible escape and the id builders (M06-14). Pure.

Principals (decision 2):

- users: ``confluencecloud:user/<instance>/<escaped accountId>``;
- groups: ``confluencecloud:group/<instance>/<escaped group id>``;
- every licensed account of the site, guests not among them:
  ``confluencecloud:licensed/<instance>``.

``<instance>`` is the instance key of :mod:`brain.connectors.confluencecloud.instance`: it holds no
``/``, so the first ``/`` of an id ends the instance. **Nothing is folded**: ids are written as the
source writes them. No name and no e-mail address is part of an id or of any model.

The escape writes each escaped character as its UTF-8 bytes (``surrogatepass``) in ``%XX`` with
upper-case hex. Form A escapes ``%``, ``/``, ``,``, every character of category ``C*`` or ``Z*`` or
that ``str.isspace()`` calls space, and a combining mark at the start. When the resulting principal
does not parse, form B escapes ``%``, ``/``, ``,`` and every character outside ``!``..``~``.
Percent-decoding either form gives back the id, so the escape is injective. An id that is still
refused or longer than 256 characters is dropped (the builders return None). The same rules as
``brain.connectors.confluence``, copied: a connector imports no other connector.
"""

from __future__ import annotations

import unicodedata

from brain.core.connector_api import InvalidPrincipal, Principal, parse_principal

NAMESPACE = "confluencecloud"
USER_KIND = "user"
GROUP_KIND = "group"
LICENSED_KIND = "licensed"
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
    if not name:
        return None
    prefix = f"{NAMESPACE}:{kind}/{instance}/"
    principal = _parsed(prefix + escape_a(name))
    if principal is None:
        principal = _parsed(prefix + escape_b(name))
    return principal


def user_principal(instance: str, account_id: str) -> Principal | None:
    """``confluencecloud:user/<instance>/<escaped accountId>``, or None when not representable."""
    return _build(USER_KIND, instance, account_id)


def group_principal(instance: str, group_id: str) -> Principal | None:
    """``confluencecloud:group/<instance>/<escaped group id>``, or None when not representable."""
    return _build(GROUP_KIND, instance, group_id)


def licensed_principal(instance: str) -> Principal | None:
    """``confluencecloud:licensed/<instance>``, or None when not representable."""
    return _parsed(f"{NAMESPACE}:{LICENSED_KIND}/{instance}")
