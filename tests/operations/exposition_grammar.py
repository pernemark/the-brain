"""A small checker of the Prometheus text exposition format 0.0.4, written for the tests.

It parses every line of a body and returns the families with their samples, raising
``AssertionError`` on anything the format does not allow: a sample before its family's ``# TYPE``,
a family announced twice, a label value with an unescaped quote or backslash, a raw newline, a
value that is not a finite number (``+Inf`` only as a bucket bound), or a sample whose name does
not belong to the family announced last. No library is used.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

_NAME = r"[a-zA-Z_:][a-zA-Z0-9_:]*"
_LABEL_NAME = r"[a-zA-Z_][a-zA-Z0-9_]*"
# A label value: any character but backslash, quote and newline, or one of the three escapes.
_VALUE = r'(?:[^\\"\n]|\\\\|\\"|\\n)*'
_LABEL = re.compile(rf'({_LABEL_NAME})="({_VALUE})"')
_SAMPLE = re.compile(
    rf"({_NAME})(?:\{{((?:{_LABEL_NAME}=\"{_VALUE}\")(?:,{_LABEL_NAME}=\"{_VALUE}\")*)?\}})? (\S+)"
)
_HELP = re.compile(rf"# HELP ({_NAME}) (.*)")
_TYPE = re.compile(rf"# TYPE ({_NAME}) (counter|gauge|histogram|summary|untyped)")
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


@dataclass
class ParsedFamily:
    name: str
    type: str
    help: str
    samples: list[tuple[str, dict[str, str], float]] = field(default_factory=list)


def unescape(value: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(value):
        char = value[i]
        if char == "\\":
            nxt = value[i + 1]
            out.append({"\\": "\\", '"': '"', "n": "\n"}[nxt])
            i += 2
        else:
            out.append(char)
            i += 1
    return "".join(out)


def _belongs(family: ParsedFamily, name: str) -> bool:
    if family.type == "histogram":
        return name in {f"{family.name}_bucket", f"{family.name}_count", f"{family.name}_sum"}
    return name == family.name


def parse(body: str) -> dict[str, ParsedFamily]:
    """The families of ``body``; ``AssertionError`` on anything outside the format."""
    assert body == "" or body.endswith("\n"), "the body ends with a newline"
    families: dict[str, ParsedFamily] = {}
    helps: dict[str, str] = {}
    current: ParsedFamily | None = None
    for line in body.splitlines():
        if match := _HELP.fullmatch(line):
            assert match.group(1) not in helps, f"HELP twice: {match.group(1)}"
            helps[match.group(1)] = match.group(2)
            continue
        if match := _TYPE.fullmatch(line):
            name = match.group(1)
            assert name not in families, f"family twice: {name}"
            assert name in helps, f"TYPE before HELP: {name}"
            current = families[name] = ParsedFamily(name, match.group(2), helps[name])
            continue
        match = _SAMPLE.fullmatch(line)
        assert match is not None, f"not a sample line: {line!r}"
        name, label_text, value_text = match.groups()
        assert current is not None, f"sample before any family: {name}"
        assert _belongs(current, name), f"sample outside family: {name}"
        labels = {k: unescape(v) for k, v in _LABEL.findall(label_text or "")}
        if value_text == "+Inf":
            raise AssertionError("an infinite value")
        assert _NUMBER.fullmatch(value_text), f"not a number: {value_text}"
        value = float(value_text)
        assert math.isfinite(value)
        if "le" in labels:
            assert labels["le"] == "+Inf" or math.isfinite(float(labels["le"]))
        current.samples.append((name, labels, value))
    return families
