"""The primitive sample shape of the operator metrics and its checks (M12-1 decision 8). Pure.

A sample is exactly ``(name, labels, value)``: ``name`` a ``str`` matching ``brain_[a-z0-9_]+``,
``labels`` a ``tuple`` of ``(label name, label value)`` pairs of ``str``, and ``value`` an ``int``
or a ``float`` (never a ``bool``) that is finite and not negative. Subclasses of these types are
refused: a collector's object could carry behaviour of its own (``__str__``, ``__eq__``).

Label names come from a fixed allow-list (``source_id``, ``connector_type``, ``kind``, ``status``,
``state``, ``enabled``, and for collectors also ``route``, ``method``, ``outcome`` and ``bucket``).
``le`` is allowed on a ``*_bucket`` sample only, which must carry it, with ``+Inf`` or a finite
decimal number as its value. No label name repeats within a sample. This module defines the shape
itself and imports no producer of samples (``brain.api.request_metrics`` is one).
"""

from __future__ import annotations

import math
import re
from typing import Final

Labels = tuple[tuple[str, str], ...]
Sample = tuple[str, Labels, float | int]

_NAME: Final = re.compile(r"brain_[a-z0-9_]+")
CATALOG_LABELS: Final = frozenset(
    {"source_id", "connector_type", "kind", "status", "state", "enabled"}
)
COLLECTOR_LABELS: Final = CATALOG_LABELS | {"route", "method", "outcome", "bucket"}
BUCKET_LABEL: Final = "le"
BUCKET_SUFFIX: Final = "_bucket"
INF_BOUND: Final = "+Inf"
_BOUND: Final = re.compile(r"[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?")


def name_ok(name: object) -> bool:
    """Whether ``name`` is exactly a ``str`` of the form ``brain_[a-z0-9_]+``."""
    return type(name) is str and _NAME.fullmatch(name) is not None


def value_ok(value: object) -> bool:
    """Whether ``value`` is exactly an ``int`` or a ``float``, finite and not negative."""
    if type(value) is int:
        return value >= 0
    return type(value) is float and math.isfinite(value) and value >= 0


def bound_value(text: str) -> float:
    """The number of an ``le`` label value (``+Inf`` is infinity), for ordering buckets."""
    return math.inf if text == INF_BOUND else float(text)


def _bound_ok(text: str) -> bool:
    return text == INF_BOUND or (_BOUND.fullmatch(text) is not None and math.isfinite(float(text)))


def labels_ok(name: str, labels: object, allowed: frozenset[str]) -> bool:
    """Whether ``labels`` is exactly a tuple of ``(str, str)`` pairs, names allowed and distinct."""
    if type(labels) is not tuple:
        return False
    seen: set[str] = set()
    for pair in labels:
        if type(pair) is not tuple or len(pair) != 2:
            return False
        key, text = pair
        if type(key) is not str or type(text) is not str or key in seen:
            return False
        seen.add(key)
        if key == BUCKET_LABEL:
            if not name.endswith(BUCKET_SUFFIX) or not _bound_ok(text):
                return False
        elif key not in allowed:
            return False
    return BUCKET_LABEL in seen or not name.endswith(BUCKET_SUFFIX)


def checked(sample: object, allowed: frozenset[str]) -> Sample | None:
    """``sample`` if it has exactly the primitive shape and passes every check, else None."""
    if type(sample) is not tuple or len(sample) != 3:
        return None
    name, labels, value = sample
    if not name_ok(name) or not value_ok(value) or not labels_ok(name, labels, allowed):
        return None
    return (name, labels, value)
