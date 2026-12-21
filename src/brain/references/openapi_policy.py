"""OpenAPI rules, pure: versions, path templates, ``$ref`` values and percent-decoding (M09-5).

Nothing here reads a file or a URL. Percent-decoding is written here because ``urllib`` is an I/O
module for the rule ``references`` (ADR 0003). A document is read alone (M09-5 decision 2): a
``$ref`` is turned into a target key, never followed.
"""

from __future__ import annotations

import re

from brain.core.text_policy import MAX_KEY_BYTES, text_ok
from brain.references.reference import CONTROL_CHARS
from brain.references.repo_path_policy import join_repo_path

METHODS = frozenset({"get", "put", "post", "delete", "options", "head", "patch", "trace", "query"})
OPENAPI_COMPONENT_TYPES = (
    "schemas",
    "responses",
    "parameters",
    "examples",
    "requestBodies",
    "headers",
    "securitySchemes",
    "links",
    "callbacks",
    "pathItems",
)
SWAGGER_ROOTS = ("definitions", "parameters", "responses", "securityDefinitions")
MAX_TEMPLATE_CHARS = 1024
_OPENAPI_VERSION = re.compile(r"3\.[0-9]{1,3}\.[0-9]{1,4}")
_TEMPLATE_CHARS = re.compile(r"[\x21-\x7e]{1,1024}")
_NAME = re.compile(r"[\x21-\x7e]{1,255}")
_COMPONENT_NAME = re.compile(r"[A-Za-z0-9._-]{1,255}")
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")
_HEX = "0123456789abcdefABCDEF"


def is_openapi_version(openapi: str | None, swagger: str | None) -> bool:
    """One of the two version fields, and only one, with a supported value (as text)."""
    if (openapi is None) == (swagger is None):
        return False
    if openapi is not None:
        return _OPENAPI_VERSION.fullmatch(openapi) is not None
    return swagger == "2.0"


def json_form(text: str) -> str | None:
    """``text`` ready for the YAML loader: ``None`` when it is JSON form with a raw tab inside a
    string, the text with every tab outside a string made a space (same length, so lines and
    columns hold) when it is JSON form, and the text unchanged otherwise (YAML form)."""
    if text.lstrip(" \t\r\n\ufeff")[:1] != "{":
        return text
    out: list[str] = []
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            if char == "\t":
                return None
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == "\t":
            char = " "
        out.append(char)
    return "".join(out)


def path_template(key: str) -> str | None:
    """``key`` (a key under ``paths``) with each parameter name blanked (``/items/{id}`` becomes
    ``/items/{}``), or ``None`` when it is not a valid template."""
    if (
        not key.startswith("/")
        or _TEMPLATE_CHARS.fullmatch(key) is None
        or "?" in key
        or "#" in key
    ):
        return None
    out: list[str] = []
    name = -1  # length of the open parameter name, or -1 when none is open
    for char in key:
        if name >= 0:
            if char == "}":
                if name < 1:
                    return None
                out.append("}")
                name = -1
            elif char in "{/":
                return None
            else:
                name += 1
                if name > 255:
                    return None
        elif char == "{":
            out.append("{")
            name = 0
        elif char == "}":
            return None
        else:
            out.append(char)
    return None if name >= 0 else "".join(out)


def operation_id(value: str | None) -> str | None:
    """``value`` when it is 1 to 255 printable ASCII characters without whitespace."""
    return value if value is not None and _NAME.fullmatch(value) is not None else None


def component_name(value: str) -> bool:
    """Whether ``value`` matches the OpenAPI component key pattern."""
    return _COMPONENT_NAME.fullmatch(value) is not None


def percent_decode(value: str) -> str | None:
    """``value`` with each ``%`` and two hex digits replaced by its byte, the bytes read as strict
    UTF-8; ``None`` for a stray ``%`` or bytes that are not UTF-8."""
    raw = bytearray()
    index = 0
    while index < len(value):
        if value[index] != "%":
            try:
                raw += value[index].encode("utf-8")
            except UnicodeEncodeError:
                return None
            index += 1
            continue
        pair = value[index + 1 : index + 3]
        if len(pair) != 2 or any(char not in _HEX for char in pair):
            return None
        raw.append(int(pair, 16))
        index += 3
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def ref_target(value: str, document_path: str) -> tuple[str | None, str | None]:
    """``(rest of an openapi: target, None)`` for a ``$ref`` value found in the document at
    ``document_path``, or ``(None, drop reason)``."""
    file_part, _, fragment = value.partition("#")
    if _SCHEME.match(file_part) is not None or file_part.startswith("//"):
        return None, "remote"
    target_path = document_path
    if file_part != "":
        decoded = percent_decode(file_part)
        if decoded is None or "?" in decoded:
            return None, "invalid"
        joined = join_repo_path(document_path, decoded)
        if joined is None:
            return None, "path"
        target_path = joined
    rest = target_path
    if fragment != "":
        decoded = percent_decode(fragment)
        if decoded is None or not decoded.startswith("/"):
            return None, "invalid"
        rest += "#" + decoded
    if CONTROL_CHARS.search(rest) is not None:
        return None, "invalid"
    if not text_ok("openapi:" + rest, MAX_KEY_BYTES):
        return None, "too_long"
    return rest, None
