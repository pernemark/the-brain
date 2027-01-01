"""The report of a dry run: counts and fixed codes only (``docs/work/M12-8.md`` decision 9). Pure.

:meth:`Report.as_dict` is exactly the ``Report`` of the console's contract (``docs/work/M13-9.md``
decision 24). Nothing a connector wrote can reach it: an error is reduced to a code by its type,
its text is never read, and an entry the guard refused is counted by the name of the refused field.
The one name a connector gives, that of a refused setting, is taken only when it is a key of the
source's stored settings (``docs/work/M12-125.md`` decision 2).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Container, Iterable
from dataclasses import dataclass, field
from typing import Any, Final

from brain.core.connector_api import (
    ConnectorError,
    ContractViolation,
    FetchRefused,
    ItemDenied,
    ItemGone,
    ItemTooLarge,
    LocalRootRefused,
    PermissionUnknown,
    SecretUnavailable,
    SettingsRefused,
)

DISCOVER: Final = "discover"
PAGE: Final = "page"
SAMPLE: Final = "sample"

TIMEOUT: Final = "timeout"
SECRET_UNAVAILABLE: Final = "secret-unavailable"
FETCH_REFUSED: Final = "fetch-refused"
CONTRACT_VIOLATION: Final = "contract-violation"
CONNECTOR_ERROR: Final = "connector-error"
SETTINGS_REFUSED: Final = "settings-refused"
ROOT_REFUSED: Final = "root-refused"

EVIDENCE: Final = "evidence"
EVIDENCE_PUBLIC: Final = "evidence-public"
READABLE: Final = frozenset({EVIDENCE, EVIDENCE_PUBLIC})

# The first that matches: `ItemTooLarge` is a `ContractViolation`.
_CALL_CODES: Final[tuple[tuple[type[ConnectorError], str], ...]] = (
    (SecretUnavailable, SECRET_UNAVAILABLE),
    (FetchRefused, FETCH_REFUSED),
    (ContractViolation, CONTRACT_VIOLATION),
    (SettingsRefused, SETTINGS_REFUSED),
    (LocalRootRefused, ROOT_REFUSED),
)
_ITEM_CODES: Final[tuple[tuple[type[ConnectorError], str], ...]] = (
    # A `PermissionSettingsRefused` is a `PermissionUnknown` too: the settings are the reason.
    (SettingsRefused, SETTINGS_REFUSED),
    (PermissionUnknown, "unknown"),
    (ItemDenied, "denied"),
    (ItemGone, "gone"),
    (ItemTooLarge, "too-large"),
    *_CALL_CODES,
)


def call_code(error: ConnectorError) -> str:
    """The code of a whole call that failed, by the error's type."""
    return next((code for kind, code in _CALL_CODES if isinstance(error, kind)), CONNECTOR_ERROR)


def item_code(error: ConnectorError) -> str:
    """The outcome of a sampled item whose evidence or content could not be read."""
    return next((code for kind, code in _ITEM_CODES if isinstance(error, kind)), CONNECTOR_ERROR)


def setting_of(error: ConnectorError, stored: Container[str]) -> str | None:
    """The setting that ``error`` refuses, when it is a key of the ``stored`` settings."""
    if not isinstance(error, SettingsRefused):
        return None
    name = SettingsRefused("", error.setting).setting  # the form of M12-124 decision 2
    return name if name is not None and name in stored else None


def _sorted(counts: Counter[str]) -> dict[str, int]:
    return {key: counts[key] for key in sorted(counts)}


@dataclass
class Report:
    """Filled while the dry run goes on. A count that was not reached stays None or empty."""

    failed_call: str | None = None
    failed_code: str | None = None
    failed_setting: str | None = None
    collections: int | None = None
    items: Counter[str] = field(default_factory=Counter)
    refused: Counter[str] = field(default_factory=Counter)
    changes: Counter[str] = field(default_factory=Counter)
    complete: bool | None = None
    next_checkpoint: bool | None = None
    sampled: int | None = None
    outcomes: Counter[str] = field(default_factory=Counter)
    fetched_bytes: int | None = None

    def fail(self, call: str, code: str, setting: str | None = None) -> None:
        self.failed_call, self.failed_code, self.failed_setting = call, code, setting

    def refuse(self, entries: Iterable[tuple[str, ...]]) -> None:
        """Count each refused entry's refused fields (names of the contract, never a value)."""
        for names in entries:
            self.refused.update(names)

    def sample(self, outcome: str, size: int) -> None:
        self.sampled = (self.sampled or 0) + 1
        self.outcomes[outcome] += 1
        self.fetched_bytes = (self.fetched_bytes or 0) + size

    @property
    def passed(self) -> bool:
        """No call failed, and every sampled item was readable."""
        return self.failed_code is None and self.outcomes.keys() <= READABLE

    def as_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "failed_call": self.failed_call,
            "failed_code": self.failed_code,
            "failed_setting": self.failed_setting,
            "collections": self.collections,
            "items": _sorted(self.items),
            "refused": _sorted(self.refused),
            "changes": _sorted(self.changes),
            "complete": self.complete,
            "next_checkpoint": self.next_checkpoint,
            "sampled": self.sampled,
            "outcomes": _sorted(self.outcomes),
            "fetched_bytes": self.fetched_bytes,
        }
