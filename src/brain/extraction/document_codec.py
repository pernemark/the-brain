"""The canonical encoding of an extraction result, and the strict decoder.

``encode`` gives one deterministic byte form per value: UTF-8 JSON with sorted keys, no spaces, no
ASCII escaping, a format version and every anchor as its canonical text, so the same bytes
extracted by the same adapter version are stored once, content-addressed (spec D6). ``decode``
refuses anything that is not exactly the encoding of a valid result: after building the value
with the constructors (which validate every rule) it encodes it again and requires the same bytes,
so every reader gets back exactly a validated value and no second spelling of it.

Both read each class through ``dataclasses.fields(<class>)``, never through the instance's
``__dict__`` or ``__dataclass_fields__``, and check exact types, so a value an adapter changed
after construction is refused when the guard rebuilds its result. Errors carry fixed text only.

Each parsed part is freed as it is built, and each plain part is made only as it is written.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable, Iterable
from itertools import chain
from typing import Any, cast

from brain.extraction.anchor_calc import anchor_text, parse_anchor
from brain.extraction.anchors import Anchor, SectionAnchor
from brain.extraction.document import Document, Element, PartFailure
from brain.extraction.document_policy import FORMAT_VERSION, MAX_ENCODED_BYTES
from brain.extraction.errors import (
    DocumentDecodeError,
    DocumentTooLarge,
    EncodedTooLarge,
    ExtractionError,
    InvalidDocument,
)
from brain.extraction.result import ExtractionFailure, ExtractionResult

_MAX_INT_DIGITS = 10
_BAD = "data is not a canonical extraction result"
_BAD_VALUE = "value cannot be encoded"


def _fields(obj: object, cls: Any) -> dict[str, Any]:
    """The fields of ``obj`` read through ``dataclasses.fields(cls)``, after an exact type check."""
    if type(obj) is not cls:
        raise InvalidDocument(_BAD_VALUE)
    return {field.name: getattr(obj, field.name) for field in dataclasses.fields(cast(Any, cls))}


def _anchor(value: object) -> str:
    return anchor_text(cast(Anchor, value))


def _optional_section(value: object) -> str | None:
    return None if value is None else _anchor(value)


def _rows(value: object) -> object:
    """``value`` itself, checked: JSON writes a tuple as it writes a list."""
    if value is None:
        return None
    if type(value) is not tuple:
        raise InvalidDocument(_BAD_VALUE)
    for row in value:
        if type(row) is not tuple or not all(type(cell) is str for cell in row):
            raise InvalidDocument(_BAD_VALUE)
    return value


def _element(element: object) -> dict[str, Any]:
    fields = _fields(element, Element)
    return {
        "kind": fields["kind"],
        "anchor": _anchor(fields["anchor"]),
        "section": _optional_section(fields["section"]),
        "text": fields["text"],
        "level": fields["level"],
        "rows": _rows(fields["rows"]),
    }


def _part_failure(failure: object) -> dict[str, Any]:
    fields = _fields(failure, PartFailure)
    return {"anchor": _anchor(fields["anchor"]), "reason": fields["reason"]}


def _all_of(value: object, cls: type) -> tuple[object, ...]:
    if type(value) is not tuple or not all(type(part) is cls for part in value):
        raise InvalidDocument(_BAD_VALUE)
    return value


def _in_turn(parts: Iterable[object]) -> Callable[[object], dict[str, Any]]:
    """The ``default=`` of :func:`encode`: it takes ``parts`` in the order they are written and no
    other object, so a part that stands as a text, a number or a cell is refused like any other."""
    waiting = iter(parts)

    def plain_part(value: object) -> dict[str, Any]:
        if value is not next(waiting, None):
            raise InvalidDocument(_BAD_VALUE)
        return _element(value) if type(value) is Element else _part_failure(value)

    return plain_part


def _outcome(outcome: object) -> dict[str, Any]:
    if type(outcome) is Document:
        fields = _fields(outcome, Document)
        return {
            "kind": "document",
            "layout": fields["layout"],
            "elements": _all_of(fields["elements"], Element),
            "part_failures": _all_of(fields["part_failures"], PartFailure),
        }
    fields = _fields(outcome, ExtractionFailure)
    return {"kind": "failure", "reason": fields["reason"]}


def encode(result: ExtractionResult) -> bytes:
    """The canonical bytes of ``result``; ``InvalidDocument`` if a value is not of its exact type
    (for example a field changed after construction). Equal results encode to equal bytes."""
    fields = _fields(result, ExtractionResult)
    outcome = _outcome(fields["outcome"])
    parts = chain(outcome.get("elements", ()), outcome.get("part_failures", ()))
    plain = {**fields, "format": FORMAT_VERSION, "outcome": outcome}
    try:
        text = json.dumps(
            plain,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
            default=_in_turn(parts),
        )
        return text.encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError):
        pass
    raise InvalidDocument(_BAD_VALUE)


# --- decoding ---------------------------------------------------------------------------------


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate key")
    return dict(pairs)


def _refuse_constant(_name: str) -> object:
    raise ValueError("constant")


def _refuse_float(_text: str) -> object:
    raise ValueError("float")


def _bounded_int(text: str) -> int:
    if len(text) > _MAX_INT_DIGITS:
        raise ValueError("integer too long")
    return int(text)


def _parse(data: bytes) -> object:
    try:
        text = data.decode("utf-8")
        return json.loads(
            text,
            object_pairs_hook=_no_duplicates,
            parse_constant=_refuse_constant,
            parse_float=_refuse_float,
            parse_int=_bounded_int,
        )
    except (ValueError, RecursionError):
        pass
    raise DocumentDecodeError(_BAD)


def _mapping(value: object, keys: tuple[str, ...]) -> dict[str, Any]:
    if type(value) is not dict or set(value) != set(keys):
        raise InvalidDocument(_BAD)
    return value


def _build_anchor(value: object) -> Anchor:
    if type(value) is not str:
        raise InvalidDocument(_BAD)
    return parse_anchor(value)


def _build_section(value: object) -> SectionAnchor | None:
    if value is None:
        return None
    anchor = _build_anchor(value)
    if type(anchor) is not SectionAnchor:
        raise InvalidDocument(_BAD)
    return anchor


def _build_rows(value: object) -> tuple[tuple[str, ...], ...] | None:
    if value is None:
        return None
    if type(value) is not list:
        raise InvalidDocument(_BAD)
    for number, row in enumerate(value):
        if type(row) is not list:
            raise InvalidDocument(_BAD)
        value[number] = tuple(row)  # in place: the parsed row is freed as its copy is made
    return tuple(value)


def _build_element(value: object) -> Element:
    item = _mapping(value, ("kind", "anchor", "section", "text", "level", "rows"))
    return Element(
        item["kind"],
        _build_anchor(item["anchor"]),
        _build_section(item["section"]),
        item["text"],
        item["level"],
        _build_rows(item["rows"]),
    )


def _build_part_failure(value: object) -> PartFailure:
    item = _mapping(value, ("anchor", "reason"))
    return PartFailure(_build_anchor(item["anchor"]), item["reason"])


def _each[Made](value: object, build: Callable[[object], Made]) -> tuple[Made, ...]:
    """Each of the parsed ``value``, built; what it was parsed to is freed as the building goes."""
    if type(value) is not list:
        raise InvalidDocument(_BAD)
    made: list[Any] = value
    for number, one in enumerate(made):
        made[number] = build(one)
    return tuple(made)


def _build_outcome(value: object) -> Document | ExtractionFailure:
    if type(value) is dict and value.get("kind") == "failure":
        return ExtractionFailure(_mapping(value, ("kind", "reason"))["reason"])
    item = _mapping(value, ("kind", "layout", "elements", "part_failures"))
    if item["kind"] != "document":
        raise InvalidDocument(_BAD)
    return Document(
        item["layout"],
        _each(item["elements"], _build_element),
        _each(item["part_failures"], _build_part_failure),
    )


def _build(value: object) -> ExtractionResult:
    keys = ("format", "content_hash", "media_type", "extractor", "extractor_version", "outcome")
    item = _mapping(value, keys)
    if type(item["format"]) is not int or item["format"] != FORMAT_VERSION:
        raise InvalidDocument(_BAD)
    return ExtractionResult(
        item["content_hash"],
        item["media_type"],
        item["extractor"],
        item["extractor_version"],
        _build_outcome(item["outcome"]),
    )


def _attempt(build: Callable[[], ExtractionResult]) -> ExtractionResult:
    """``build()``, or a decode error with fixed text raised after the ``try`` has finished, so
    the error has neither a cause nor a context."""
    too_large = False
    try:
        return build()
    except DocumentTooLarge:
        too_large = True
    except (ExtractionError, ValueError, TypeError, KeyError):
        pass
    raise EncodedTooLarge(_BAD) if too_large else DocumentDecodeError(_BAD)


def decode(data: bytes) -> ExtractionResult:
    """The result whose canonical encoding is exactly ``data``; ``DocumentDecodeError`` for
    anything else (``EncodedTooLarge``, a subclass, when a size bound is the reason)."""
    if type(data) is not bytes:
        raise DocumentDecodeError(_BAD)
    if len(data) > MAX_ENCODED_BYTES:
        raise EncodedTooLarge(_BAD)
    parsed = [_parse(data)]
    result = _attempt(lambda: _build(parsed.pop()))  # nothing parsed is left when it is encoded
    if _attempt_encode(result) != data:
        raise DocumentDecodeError(_BAD)
    return result


def _attempt_encode(result: ExtractionResult) -> bytes | None:
    try:
        return encode(result)
    except ExtractionError:
        return None
