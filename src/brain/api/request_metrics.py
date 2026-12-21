"""Per-process request metrics of the caller-facing app (M12-10 criterion 10).

The counters and the duration histogram live in one :class:`RequestMetrics` per app. A composition
root that wants them passes its own recorder to ``create_app(metrics=...)`` and reads
:meth:`RequestMetrics.samples`. The caller-facing app has no route that serves them
(``docs/work/M09-1.md``, decision 4).

Every label comes from a fixed set or from code, never from a request: ``route`` is the matched
route's path template or ``<unmatched>``, ``method`` one of :data:`METHODS` or ``OTHER``,
``status`` a three-digit status code, ``outcome`` one of ``brain.api.auth_outcome.OUTCOMES`` and
``bucket`` one of ``requests`` and ``failures``. A value outside its set is counted under the fixed
``other`` (or ``OTHER``), so the label sets stay bounded whatever callers send.

Samples are exact primitive tuples ``(name, labels, value)``, ``labels`` a tuple of ``(name,
value)`` pairs, so an exposition (M12-1) reads them without importing this package.
"""

from __future__ import annotations

from typing import Final

from brain.api.auth_outcome import OUTCOMES
from brain.api.rate_limiter import FAILURES, REQUESTS

REQUESTS_TOTAL: Final = "brain_api_requests_total"
DURATION: Final = "brain_api_request_duration_seconds"
AUTHENTICATIONS_TOTAL: Final = "brain_api_authentications_total"
RATE_LIMITED_TOTAL: Final = "brain_api_rate_limited_total"
RUN_TIMEOUTS_TOTAL: Final = "brain_api_run_timeouts_total"

UNMATCHED: Final = "<unmatched>"
METHODS: Final = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
BUCKETS: Final = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
_LIMITED: Final = frozenset({REQUESTS, FAILURES})
_OTHER: Final = "other"

Labels = tuple[tuple[str, str], ...]
Sample = tuple[str, Labels, float]


def _status(status: int) -> str:
    return str(status) if type(status) is int and 100 <= status <= 599 else _OTHER


def _le(bound: float) -> str:
    return repr(bound)


class RequestMetrics:
    """Counters and a histogram keyed by fixed labels. Holds no request, header or caller."""

    def __init__(self) -> None:
        self._requests: dict[tuple[str, str, str], int] = {}
        self._durations: dict[str, list[int]] = {}
        self._sums: dict[str, float] = {}
        self._authentications: dict[str, int] = {}
        self._limited: dict[str, int] = {}
        self._timeouts = 0

    def __repr__(self) -> str:
        return "<RequestMetrics>"

    def request(self, route: str, method: str, status: int, seconds: float) -> None:
        """Count one answered request and its duration. ``route`` is a template or unmatched."""
        verb = method if method in METHODS else "OTHER"
        key = (route, verb, _status(status))
        self._requests[key] = self._requests.get(key, 0) + 1
        counts = self._durations.setdefault(route, [0] * (len(BUCKETS) + 1))
        index = next((i for i, bound in enumerate(BUCKETS) if seconds <= bound), len(BUCKETS))
        counts[index] += 1
        self._sums[route] = self._sums.get(route, 0.0) + max(0.0, seconds)

    def authentication(self, outcome: str) -> None:
        """Count one authentication outcome."""
        label = outcome if outcome in OUTCOMES else _OTHER
        self._authentications[label] = self._authentications.get(label, 0) + 1

    def rate_limited(self, bucket: str) -> None:
        """Count one 429 by the bucket that was empty."""
        label = bucket if bucket in _LIMITED else _OTHER
        self._limited[label] = self._limited.get(label, 0) + 1

    def run_timeout(self) -> None:
        """Count one run that went over its hold bound."""
        self._timeouts += 1

    def samples(self) -> tuple[Sample, ...]:
        """Every value, as ``(name, labels, value)`` with labels sorted by name."""
        found: list[Sample] = []
        for (route, method, status), count in sorted(self._requests.items()):
            labels = (("method", method), ("route", route), ("status", status))
            found.append((REQUESTS_TOTAL, labels, float(count)))
        for route, counts in sorted(self._durations.items()):
            running = 0
            for bound, count in zip((*map(_le, BUCKETS), "+Inf"), counts, strict=True):
                running += count
                found.append((f"{DURATION}_bucket", (("le", bound), ("route", route)), running))
            found.append((f"{DURATION}_count", (("route", route),), float(running)))
            found.append((f"{DURATION}_sum", (("route", route),), self._sums.get(route, 0.0)))
        for outcome, count in sorted(self._authentications.items()):
            found.append((AUTHENTICATIONS_TOTAL, (("outcome", outcome),), float(count)))
        for bucket, count in sorted(self._limited.items()):
            found.append((RATE_LIMITED_TOTAL, (("bucket", bucket),), float(count)))
        found.append((RUN_TIMEOUTS_TOTAL, (), float(self._timeouts)))
        return tuple((name, labels, float(value)) for name, labels, value in found)
