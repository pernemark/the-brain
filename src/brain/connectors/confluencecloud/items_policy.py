"""Ids, paths, titles, revisions, links and CQL of Confluence Cloud items (M06-15). Pure.

- **External ids:** a page has its content id, a blog post ``blog<digits>`` (the two have
  resources of their own, so the reference says which), an attachment its ``att<digits>`` id. An
  entry whose id does not match is never sent: ``discover`` records it ``skipped`` under
  :func:`invalid_ref`.
- **Collection ids:** the space key under form B of the package's escape.
- **Paths:** ``<space>/<title>`` and ``<space>/<holder title>/<file name>``, as for the
  self-hosted edition (copied: a connector imports no other).
- **Links:** the configured site and ``/wiki``, then the item's own documented ``_links.webui``,
  accepted only as a plain path.
- **CQL:** fixed type names and double-quoted strings with ``\\`` and ``"`` escaped.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import UTC, datetime

from brain.connectors.confluencecloud.principal_policy import escape_b
from brain.core.connector_api import MAX_PATH_BYTES, MAX_TITLE_BYTES, InvalidValue, ItemRef

NUMBER = re.compile(r"[0-9]{1,19}", re.ASCII)
ATTACHMENT_ID = re.compile(r"att[0-9]{1,19}", re.ASCII)
BLOG_PREFIX = "blog"
MEDIA_TYPE = re.compile(r"[!-~]{1,255}", re.ASCII)
FALLBACK_MEDIA_TYPE = "application/octet-stream"
PAGE_MEDIA_TYPE = "text/html; charset=utf-8"
INVALID_PREFIX = "invalid:"
TYPES = ("page", "blogpost", "attachment")
HOLDER_TYPES = ("page", "blogpost")
_UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
_PERCENT = re.compile(rb"%([0-9A-Fa-f]{2})")
_LINK = re.compile(r"/[!-~]{0,4095}", re.ASCII)


def number(value: object) -> str | None:
    """``value`` when it is exactly a ``str`` of 1 to 19 ASCII digits, else None."""
    if type(value) is not str or NUMBER.fullmatch(value) is None:
        return None
    return value


def external_id(kind: str, value: object) -> str | None:
    """The external id of the source's id ``value`` of a ``kind``, else None."""
    if kind == "attachment":
        ok = type(value) is str and ATTACHMENT_ID.fullmatch(value) is not None
        return str(value) if ok else None
    found = number(value)
    if found is None:
        return None
    return BLOG_PREFIX + found if kind == "blogpost" else found


def source_id(external: object) -> tuple[str, str] | None:
    """(kind, the source's id) of one of this connector's external ids, else None."""
    if number(external) is not None:
        return "page", str(external)
    if type(external) is not str:
        return None
    if ATTACHMENT_ID.fullmatch(external) is not None:
        return "attachment", external
    rest = external.removeprefix(BLOG_PREFIX)
    if rest != external and NUMBER.fullmatch(rest) is not None:
        return "blogpost", rest
    return None


def _needs_a(char: str, first: bool) -> bool:
    if char in "%/\\":
        return True
    category = unicodedata.category(char)
    if category[0] in ("C", "Z") and char != " ":
        return True
    return first and category[0] == "M"


def _percent(char: str) -> str:
    return "".join(f"%{byte:02X}" for byte in char.encode("utf-8", "surrogatepass"))


def _escape_a(text: str) -> str:
    return "".join(_percent(c) if _needs_a(c, i == 0) else c for i, c in enumerate(text))


def _first_escaped(text: str) -> str:
    if text and (set(text) == {"."} or set(text) == {" "}):
        return _percent(text[0]) + text[1:]
    return text


def _contract_ok(path: str) -> bool:
    try:
        ItemRef("x", path)
    except InvalidValue:
        return False
    return True


def segment(text: str) -> str:
    """One reversible path segment for ``text`` (form A where the contract accepts it, else form
    B); an empty ``text`` gives ``""``, which no path accepts."""
    escaped = _first_escaped(_escape_a(text))
    if escaped and _contract_ok(escaped):
        return escaped
    return _first_escaped(escape_b(text).replace("\\", "%5C"))


def unsegment(text: str) -> str:
    """The text of one escaped segment."""
    raw = text.encode("utf-8", "surrogatepass")
    return _PERCENT.sub(lambda m: bytes([int(m[1], 16)]), raw).decode("utf-8", "surrogatepass")


def collection_id(space_key: str) -> str:
    return escape_b(space_key)


def item_path(space_key: str, names: tuple[str, ...], external_id: str) -> str:
    """``<space>/<names...>`` escaped, or ``<space>/<external id>`` when the contract refuses it
    or it is longer than ``MAX_PATH_BYTES``."""
    path = "/".join((segment(space_key), *(segment(name) for name in names)))
    if len(path.encode("utf-8")) <= MAX_PATH_BYTES and _contract_ok(path):
        return path
    return f"{segment(space_key)}/{external_id}"


def invalid_ref(space_key: str, kind: str, raw: str) -> tuple[str, str]:
    """The external id and path of a result whose id is malformed: a digest of its raw id text,
    so it is never sent as it is and two raw ids never share one."""
    digest = hashlib.sha256(f"{kind}\x00{raw}".encode("utf-8", "surrogatepass")).hexdigest()[:32]
    return f"{INVALID_PREFIX}{kind}:{digest}", f"{segment(space_key)}/{kind}-invalid-{digest}"


def version_number(value: object) -> int | None:
    """The ``number`` of a ``version`` object when it is an integer from 1, else None."""
    number = value.get("number") if type(value) is dict else None
    if type(number) is not int or not 1 <= number < 10**18:
        return None
    return number


def revision(number: int) -> str:
    return str(number)


def change_key(external_id: str, number: int) -> str:
    return f"{external_id}:{number}"


def clean_text(text: str) -> str:
    """``text`` without NUL and lone surrogates ("Connector items" rule 18)."""
    return "".join(c for c in text if c != "\x00" and not 0xD800 <= ord(c) <= 0xDFFF)


def clean_title(value: object) -> str:
    """A title: text cleaned, then cut to ``MAX_TITLE_BYTES`` at a character boundary."""
    cleaned = clean_text(value) if type(value) is str else ""
    data = cleaned.encode("utf-8")
    if len(data) <= MAX_TITLE_BYTES:
        return cleaned
    return data[:MAX_TITLE_BYTES].decode("utf-8", "ignore")


def media_type(value: object) -> str:
    """An attachment's ``mediaType`` when it is printable ASCII of at most 255 characters with
    a ``/``, else ``application/octet-stream``."""
    if type(value) is str and MEDIA_TYPE.fullmatch(value) is not None and "/" in value:
        return value
    return FALLBACK_MEDIA_TYPE


def encoded(value: str) -> str:
    """``value`` percent-encoded as a whole, nothing left safe."""
    raw = value.encode("utf-8", "surrogatepass")
    return "".join(chr(b) if b in _UNRESERVED else f"%{b:02X}" for b in raw)


def requestable(value: str) -> bool:
    """A value may be put into a request: never empty, ``.`` or ``..``."""
    return type(value) is str and value not in ("", ".", "..")


def web_url(base_url: str, link: object) -> str | None:
    """``<site>/wiki<link>`` for the item's own ``_links.webui``, or None when it is not a plain
    path: printable ASCII from one ``/``, no backslash and no ``.`` or ``..`` segment."""
    if type(link) is not str or _LINK.fullmatch(link) is None:
        return None
    if link.startswith("//") or "\\" in link:
        return None
    path = link.partition("#")[0].partition("?")[0]
    for part in path.split("/"):
        try:
            if unsegment(part) in (".", ".."):
                return None
        except UnicodeDecodeError:
            return None
    return f"{base_url}/wiki{link}"


def cql_string(value: str) -> str:
    """A double-quoted CQL string with ``\\`` and ``"`` escaped by a backslash."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def cql_date(moment: datetime) -> str:
    """``yyyy-MM-dd HH:mm`` in UTC, as a CQL date value."""
    return moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M")


def attachments_cql(space_key: str) -> str:
    return f"space = {cql_string(space_key)} and type = attachment order by created asc"


def changes_cql(space_keys: tuple[str, ...], since: str | None) -> str:
    spaces = ", ".join(cql_string(key) for key in space_keys)
    clause = f"space in ({spaces}) and type in ({', '.join(TYPES)})"
    if since is not None:
        clause += f" and lastmodified >= {cql_string(since)}"
    return clause + " order by lastmodified asc"
