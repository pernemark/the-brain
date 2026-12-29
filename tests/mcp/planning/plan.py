"""The form of a plan (``docs/work/M10-9.md`` decision 1): data that can be checked.

``{"work_item", "caller", "steps": [{"say", "citations": [{"asset", "link", "revision", "anchor",
"quote"}]}]}``. ``anchor`` is null where the tool gave none. Nothing else is accepted."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

QUOTE_LEAST: Final = 20
QUOTE_MOST: Final = 300
_PLAN: Final = {"work_item", "caller", "steps"}
_STEP: Final = {"say", "citations"}
_CITATION: Final = {"asset", "link", "revision", "anchor", "quote"}


class InvalidPlan(ValueError):
    """``reason`` is one of ``not_a_plan``, ``unknown_key``, ``missing_key``, ``no_step``,
    ``step_without_citation``, ``wrong_type`` and ``quote_length``."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Citation:
    asset: str
    link: str
    revision: str
    anchor: str | None
    quote: str


@dataclass(frozen=True)
class Step:
    say: str
    citations: tuple[Citation, ...]


@dataclass(frozen=True)
class Plan:
    work_item: str
    caller: str
    steps: tuple[Step, ...]


def _object(value: object, keys: set[str]) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise InvalidPlan("not_a_plan")
    if set(value) - keys:
        raise InvalidPlan("unknown_key")
    if keys - set(value):
        raise InvalidPlan("missing_key")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidPlan("wrong_type")
    return value


def _citation(value: object) -> Citation:
    found = _object(value, _CITATION)
    anchor, quote = found["anchor"], _text(found["quote"])
    if not QUOTE_LEAST <= len(quote) <= QUOTE_MOST:
        raise InvalidPlan("quote_length")
    return Citation(
        _text(found["asset"]),
        _text(found["link"]),
        _text(found["revision"]),
        None if anchor is None else _text(anchor),
        quote,
    )


def _step(value: object) -> Step:
    found = _object(value, _STEP)
    citations = found["citations"]
    if not isinstance(citations, list) or not citations:
        raise InvalidPlan("step_without_citation")
    return Step(_text(found["say"]), tuple(_citation(one) for one in citations))


def parse(data: object) -> Plan:
    found = _object(data, _PLAN)
    steps = found["steps"]
    if not isinstance(steps, list) or not steps:
        raise InvalidPlan("no_step")
    made = tuple(_step(one) for one in steps)
    return Plan(_text(found["work_item"]), _text(found["caller"]), made)
