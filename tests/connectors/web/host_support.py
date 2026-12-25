"""Helpers of the tests of long host names (``docs/work/M12-90.md``): the way of before that item,
made-up hosts, and a watch over the standard library's ``idna`` codec and its ``nameprep``.

The watch patches nothing. It asks the interpreter for every start of the two functions, so it also
sees a call that goes round the module's own way to the codec, and calls in other threads. All
hosts are synthetic.
"""

from __future__ import annotations

import ipaddress
import random
import sys
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from encodings import idna
from types import CodeType
from typing import Any

DOTS = ".\u3002\uff0e\uff61"
_LDH = set("abcdefghijklmnopqrstuvwxyz0123456789-")


def nfkc(text: str) -> str:
    return unicodedata.ucd_3_2_0.normalize("NFKC", text)


def labels_of(text: str) -> list[str]:
    for dot in DOTS[1:]:
        text = text.replace(dot, ".")
    return text.split(".")


# --- the way of before M12-90 ---


def host_before(text: str) -> str | None:
    """``normal_host`` for a name or an IPv4 literal: the codec on it all, then the checks."""
    if text == "" or "%" in text:
        return None
    try:
        name = text.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    name = name.removesuffix(".").lower()
    labels = name.split(".")
    if name == "" or len(name) > 253 or not all(_label_before(label) for label in labels):
        return None
    if labels[-1][0].isdigit():
        try:
            return name if str(ipaddress.IPv4Address(name)) == name else None
        except ValueError:
            return None
    return name


def _label_before(label: str) -> bool:
    if not 1 <= len(label) <= 63 or not set(label) <= _LDH or "-" in (label[0], label[-1]):
        return False
    if not label.startswith("xn--"):
        return True
    try:
        decoded = label[4:].encode("ascii").decode("punycode")
        return decoded.encode("idna").decode("ascii") == label
    except UnicodeError:
        return False


# --- what the codec and nameprep are given ---


@dataclass
class Asked:
    """The texts that reached the codec (``encoded``), and those that reached ``nameprep``: from the
    codec itself (``codec``), and from elsewhere, before the codec had its first text (``bound``)
    and after that (``bound_later``)."""

    encoded: list[str] = field(default_factory=list)
    bound: list[str] = field(default_factory=list)
    bound_later: list[str] = field(default_factory=list)
    codec: list[str] = field(default_factory=list)

    @property
    def everything(self) -> list[str]:
        return self.encoded + self.bound + self.bound_later + self.codec

    @property
    def characters(self) -> int:
        return sum(map(len, self.everything))


@contextmanager
def watched() -> Iterator[Asked]:
    asked = Asked()
    encode, prepare = idna.Codec.encode.__code__, idna.nameprep.__code__
    of_the_codec = {idna.ToASCII.__code__, idna.ToUnicode.__code__}
    monitoring: Any = sys.monitoring
    tool = monitoring.PROFILER_ID

    def started(code: CodeType, _: int) -> None:
        frame = sys._getframe(1)
        assert frame.f_code is code
        if code is encode:
            asked.encoded.append(frame.f_locals["input"])
        elif frame.f_back is not None and frame.f_back.f_code in of_the_codec:
            asked.codec.append(frame.f_locals["label"])
        else:
            (asked.bound_later if asked.encoded else asked.bound).append(frame.f_locals["label"])

    event = monitoring.events.PY_START
    monitoring.use_tool_id(tool, "idna watch")
    try:
        monitoring.register_callback(tool, event, started)
        for code in (encode, prepare):
            monitoring.set_local_events(tool, code, event)
        yield asked
    finally:
        for code in (encode, prepare):
            monitoring.set_local_events(tool, code, 0)
        monitoring.register_callback(tool, event, None)
        monitoring.free_tool_id(tool)


# --- made-up hosts ---

LATIN = "abcdefghijklmnopqrstuvwxyz"
WIDE = "".join(chr(0xFF41 + n) for n in range(26))  # full-width a to z
ACCENTS = "\u00e0\u00e9\u00fc\u00f1\u1ec7\u1ed3\u01d6"  # preparation joins them again when apart
SCRIPTS = (
    LATIN,
    LATIN + "0123456789-",
    WIDE,
    LATIN + ACCENTS,
    ACCENTS + ACCENTS.upper(),
    "\u0430\u0431\u0432\u0433\u0434\u0416\u0418",  # Cyrillic
    "\u03b1\u03b2\u03b3\u03ac\u03c2\u03a9",  # Greek
    "\u4e00\u4e8c\u5c71\u5ddd\u6771\u4eac",  # CJK
    "\u3042\u304c\u30ab\u30ac\uff76",  # kana, one half-width
    "\ud55c\uae00\uac00\ub098",  # Hangul
    "\u0915\u0916\u0928\u093f",  # Devanagari
    "\u05d0\u05d1\u05d2\u05e9",  # Hebrew, right to left
    "\u0627\u0628\u062a\u0645",  # Arabic, right to left
)
REMOVED = "\u00ad\u200b\u2060\ufeff\u034f\u180b\ufe00"
GROWING = "\u00df\ufb03\u01c4\u1f80\u33ab\u2167\u3300\ufdfa"
BAD = "\u00a0_ $\u2028\u0085\u2488\u2024\u00bd"  # refused, or ASCII that is no letter


def _a_label(rng: random.Random) -> str:
    """An ``xn--`` label, right as often as not."""
    letters = "".join(rng.choice(rng.choice(SCRIPTS[3:])) for _ in range(rng.randint(1, 12)))
    if rng.random() < 0.7:
        try:
            return "xn--" + idna.nameprep(letters).encode("punycode").decode("ascii")
        except UnicodeError:
            pass
    if rng.random() < 0.3:
        letters += rng.choice(GROWING) * rng.randint(1, 4)
    label = "xn--" + letters.encode("punycode").decode("ascii")
    return label if rng.random() < 0.5 else label[:-1] + rng.choice(LATIN)


def _label(rng: random.Random) -> str:
    kind = rng.random()
    if kind < 0.08:
        label = _a_label(rng)
        return label.upper() if rng.random() < 0.2 else label
    script = rng.choice(SCRIPTS)
    longest = 70 if kind < 0.2 else 14
    label = "".join(rng.choice(script) for _ in range(rng.randint(1, longest)))
    if kind > 0.9:
        label += rng.choice(GROWING) * rng.choice((1, 1, 2, 5, 9))
    if 0.86 < kind < 0.88:
        label += rng.choice(BAD)
    if 0.84 < kind < 0.86:
        label += rng.choice(rng.choice(SCRIPTS))  # another direction now and then
    if rng.random() < 0.3:
        label = unicodedata.normalize("NFD", label)
    if rng.random() < 0.25:
        most = 200 if rng.random() < 0.2 else 4
        for _ in range(rng.randint(1, most)):
            at = rng.randint(0, len(label))
            label = label[:at] + rng.choice(REMOVED) + label[at:]
    return label


def made_up_host(rng: random.Random, longest: int = 512) -> str:
    """One host of up to ``longest`` characters: often good, often nearly so."""
    dots = DOTS if rng.random() < 0.4 else "."
    count = rng.choice((1, 1, 2, 2, 2, 3, 3, 4, 6))
    text = ""
    for n in range(count):
        text += ("" if n == 0 else rng.choice(dots)) + _label(rng)
    ending = rng.random()
    if ending < 0.1:
        text += rng.choice(dots)
    elif ending < 0.12:
        at = rng.randint(0, len(text))
        text = text[:at] + rng.choice(dots) * 2 + text[at:]
    return text[:longest]
