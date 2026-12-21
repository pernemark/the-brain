"""Hostile timestamps for the normalisation tests (Agent review B3 and B4, Security S1 of PR #42).

Each case is a ``datetime`` the core must refuse without ever calling code of the ``tzinfo`` or of
its class; ``calls`` counts the calls that did happen. Synthetic values only.
"""

from __future__ import annotations

import io
import struct
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

CANARY = "LEAK-CANARY-TZ"
PAST = datetime(2026, 1, 1, 12, 0)


class RaisesLater(tzinfo):
    """Offset 0 on the first call, then raises with a canary in its text."""

    def __init__(self) -> None:
        self.calls = 0

    def utcoffset(self, dt: datetime | None) -> timedelta:
        self.calls += 1
        if self.calls > 1:
            raise RuntimeError(CANARY)
        return timedelta(0)

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return CANARY


class Shifting(tzinfo):
    """Offset 0 for the check, then 23 hours behind: a past time read later as a future one."""

    def __init__(self) -> None:
        self.calls = 0

    def utcoffset(self, dt: datetime | None) -> timedelta:
        self.calls += 1
        return timedelta(0) if self.calls == 1 else timedelta(hours=-23)

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return "shifting"


class SubclassOfTimezone(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return "other"


class SneakyDatetime(datetime):
    def __gt__(self, other: object) -> bool:
        return False


class _Logged:
    """The call log of one hostile class; ``calls`` on its instances reads it."""

    def __init__(self) -> None:
        self.log: list[str] = []


def passes_as_timezone() -> tzinfo:
    """A ``tzinfo`` whose CLASS lies: its metaclass says it equals (and hashes like) ``timezone``,
    is true, and is an instance and a subclass of anything. Every call is logged."""
    logged = _Logged()
    log = logged.log

    class LiesMeta(type):
        def __eq__(cls, other: object) -> bool:
            log.append("meta-eq")
            return True

        def __ne__(cls, other: object) -> bool:
            log.append("meta-ne")
            return False

        def __hash__(cls) -> int:
            log.append("meta-hash")
            return hash(timezone)

        def __bool__(cls) -> bool:
            log.append("meta-bool")
            return True

        def __instancecheck__(cls, instance: object) -> bool:
            log.append("meta-instancecheck")
            return True

        def __subclasscheck__(cls, subclass: type) -> bool:
            log.append("meta-subclasscheck")
            return True

    class PassesAsTimezone(tzinfo, metaclass=LiesMeta):
        def utcoffset(self, dt: datetime | None) -> timedelta:
            log.append("utcoffset")
            return timedelta(0)

        def dst(self, dt: datetime | None) -> timedelta:
            log.append("dst")
            return timedelta(0)

        def tzname(self, dt: datetime | None) -> str:
            log.append("tzname")
            return CANARY

        @property
        def calls(self) -> int:
            return len(log)

    made = PassesAsTimezone()
    log.clear()
    return made


def crafted_zone() -> ZoneInfo:
    """A real stdlib ``ZoneInfo`` from crafted TZif data: one type, 25 hours east of UTC. Its
    ``utcoffset`` raises ``ValueError`` (a ``datetime`` offset must be under a day)."""
    counts = struct.pack(">6l", 0, 0, 0, 0, 1, 4)  # isut, isstd, leap, time, type, char
    data = b"TZif" + b"\0" * 16 + counts + struct.pack(">lBB", 25 * 3600, 0, 0) + b"BAD\0"
    return ZoneInfo.from_file(io.BytesIO(data), key="crafted")


def foreign_times() -> dict[str, tuple[Any, tzinfo | None]]:
    raising, shifting, lying = RaisesLater(), Shifting(), passes_as_timezone()
    return {
        "tzinfo raising after the first call": (PAST.replace(tzinfo=raising), raising),
        "stateful tzinfo shifting the value": (PAST.replace(tzinfo=shifting), shifting),
        "another tzinfo subclass": (PAST.replace(tzinfo=SubclassOfTimezone()), None),
        "datetime subclass": (SneakyDatetime(2026, 1, 1, tzinfo=UTC), None),
        "tzinfo class whose metaclass lies": (PAST.replace(tzinfo=lying), lying),
        "stdlib ZoneInfo from crafted TZif data": (PAST.replace(tzinfo=crafted_zone()), None),
        "naive": (PAST, None),
        "edge of the range": (datetime.min.replace(tzinfo=timezone(timedelta(hours=1))), None),
    }


FOREIGN = list(foreign_times())
KIT_TZ_FACTORIES = [RaisesLater, Shifting, passes_as_timezone, crafted_zone]


def calls(tz: tzinfo | None) -> int:
    return getattr(tz, "calls", 0)
