"""Whether the arguments of a tool call are those of its schema (pure, no I/O;
``docs/work/M13-15.md`` decision 5): the SDK does not check them.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from brain.operations.mcp_answer_calc import invalid

_TYPES: Final[Mapping[str, type]] = {
    "string": str,
    "integer": int,
    "boolean": bool,
    "array": list,
    "object": dict,
    "null": type(None),
}


def _fits(value: object, schema: Mapping[str, Any]) -> bool:
    # By exact type: ``True`` is no integer, and neither is ``1.0``.
    kinds = schema["type"]
    if type(value) not in [_TYPES[each] for each in ([kinds] if type(kinds) is str else kinds)]:
        return False
    if type(value) is int:
        least: int = schema["minimum"]
        most: int = schema["maximum"]
        return least <= value <= most
    if isinstance(value, list):
        return schema["minItems"] <= len(value) <= schema.get("maxItems", len(value)) and all(
            _fits(entry, schema["items"]) for entry in value
        )
    return "enum" not in schema or value in schema["enum"]


def checked(tool_schema: Mapping[str, Any], arguments: Mapping[str, Any]) -> None:
    """:class:`Refused` when the arguments are not those of the tool's schema."""
    fields = tool_schema["properties"]
    for field in arguments:
        if field not in fields:
            raise invalid()  # an unknown name is the client's own text: it is not repeated
    for field in tool_schema["required"]:
        if field not in arguments:
            raise invalid(field)
    for field, value in arguments.items():
        if not _fits(value, fields[field]):
            raise invalid(field)
