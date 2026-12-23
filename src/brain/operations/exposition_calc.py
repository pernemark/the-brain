"""The Prometheus text exposition format 0.0.4, written by hand (M12-1 decision 6). Pure: no I/O.

:func:`render` writes ``# HELP`` and ``# TYPE`` once per family, then the family's samples, with
families ordered by name and samples ordered by name, labels and bucket bound, so the same input
gives the same bytes whatever order the samples arrived in. Label values are escaped (``\\``,
``"`` and newline); label names come only from the allow-lists of ``metric_samples``.

- Catalog samples must belong to a declared :class:`Family`; collector samples must not (a
  collector never writes into an operator family). A collector family's type follows its name:
  ``*_bucket`` with ``le`` (and the ``*_count`` and ``*_sum`` beside it) a histogram, ``*_total`` a
  counter, anything else a gauge.
- A sample that fails a check of ``metric_samples``, belongs to no family it may use, or repeats a
  name and label set already written is dropped and counted; the caller logs the count only.
- Values are finite and not negative: ``NaN`` and infinities never appear, except as the ``+Inf``
  bound of a histogram bucket.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from brain.operations.metric_samples import (
    BUCKET_LABEL,
    BUCKET_SUFFIX,
    CATALOG_LABELS,
    COLLECTOR_LABELS,
    Labels,
    Sample,
    bound_value,
    checked,
)

FamilyType = Literal["gauge", "counter", "histogram"]
COLLECTED_HELP: Final = "In-process metric passed in by the composition root."
_HISTOGRAM_PARTS: Final = ("_count", "_sum")


@dataclass(frozen=True)
class Family:
    """One metric family: its name, type and fixed help text."""

    name: str
    type: FamilyType
    help: str


def escape_label(value: str) -> str:
    """A label value as the format writes it: backslash, double quote and newline escaped."""
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def escape_help(text: str) -> str:
    """Help text as the format writes it: backslash and newline escaped."""
    return text.replace("\\", "\\\\").replace("\n", "\\n")


def _number(value: float | int) -> str:
    return str(value) if type(value) is int else repr(float(value))


def _line(sample: Sample) -> str:
    name, labels, value = sample
    if not labels:
        return f"{name} {_number(value)}"
    shown = ",".join(f'{key}="{escape_label(text)}"' for key, text in labels)
    return f"{name}{{{shown}}} {_number(value)}"


def _ordered(labels: Labels) -> Labels:
    # Names sorted, ``le`` last, as the reference clients write it.
    return tuple(sorted(labels, key=lambda pair: (pair[0] == BUCKET_LABEL, pair[0])))


def _sort_key(sample: Sample) -> tuple[str, Labels, float, float]:
    name, labels, value = sample
    rest = tuple(sorted(pair for pair in labels if pair[0] != BUCKET_LABEL))
    bound = next((bound_value(text) for key, text in labels if key == BUCKET_LABEL), 0.0)
    # The value last: of two samples with one name and label set, the smaller is kept.
    return (name, rest, bound, float(value))


def _collected_family(name: str, histograms: frozenset[str]) -> tuple[str, FamilyType]:
    if name.endswith(BUCKET_SUFFIX):
        return name.removesuffix(BUCKET_SUFFIX), "histogram"
    for part in _HISTOGRAM_PARTS:
        if name.endswith(part) and name.removesuffix(part) in histograms:
            return name.removesuffix(part), "histogram"
    return name, "counter" if name.endswith("_total") else "gauge"


def _declared_family(name: str, declared: dict[str, Family]) -> str | None:
    if name in declared:
        return name
    for part in (BUCKET_SUFFIX, *_HISTOGRAM_PARTS):
        base = name.removesuffix(part)
        if base != name and base in declared and declared[base].type == "histogram":
            return base
    return None


def render(
    declared: Sequence[Family], catalog: Iterable[object], collected: Iterable[object]
) -> tuple[str, int]:
    """The exposition text of every valid sample, and how many samples were dropped."""
    families = {family.name: family for family in declared}
    grouped: dict[str, list[Sample]] = {}
    dropped = 0
    for raw in catalog:
        sample = checked(raw, CATALOG_LABELS)
        owner = None if sample is None else _declared_family(sample[0], families)
        if sample is None or owner is None:
            dropped += 1
            continue
        grouped.setdefault(owner, []).append(sample)
    valid: list[Sample] = []
    for raw in collected:
        sample = checked(raw, COLLECTOR_LABELS)
        if sample is None:
            dropped += 1
        else:
            valid.append(sample)
    histograms = frozenset(
        name.removesuffix(BUCKET_SUFFIX) for name, _, _ in valid if name.endswith(BUCKET_SUFFIX)
    )
    own: dict[str, Family] = {}
    for sample in valid:
        name, kind = _collected_family(sample[0], histograms)
        if (
            name in families
            or _declared_family(sample[0], families) is not None
            or (kind != "histogram" and name in histograms)
        ):
            dropped += 1  # an operator family, or a plain sample named like a histogram
            continue
        own.setdefault(name, Family(name, kind, COLLECTED_HELP))
        grouped.setdefault(name, []).append(sample)
    lines: list[str] = []
    for name in sorted(grouped):
        family = families.get(name) or own[name]
        lines.append(f"# HELP {name} {escape_help(family.help)}")
        lines.append(f"# TYPE {name} {family.type}")
        written: set[tuple[str, Labels]] = set()
        for name_, labels, value in sorted(grouped[name], key=_sort_key):
            key = (name_, tuple(sorted(labels)))
            if key in written:
                dropped += 1
                continue
            written.add(key)
            lines.append(_line((name_, _ordered(labels), value)))
    return ("\n".join(lines) + "\n" if lines else ""), dropped
