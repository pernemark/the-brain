"""What onboarding checks about a definition without a database (``docs/work/M12-8.md`` decision 4):
its shape, its connector type, both schedules, addresses that hold a credential
(``docs/work/M13-6.md`` decision 12) and the platform secrets it names. What it warns about is the
scheduler's own freshness rule."""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from typing import Final

from brain.config import Settings
from brain.core.cron_calc import InvalidCron, longest_gap, parse
from brain.operations import onboard_calc
from brain.operations.onboard_definition import Definition, check_shape
from brain.operations.onboard_source import INVALID, Refused
from brain.permissions.evaluator import freshness_from_settings

NO_RECONCILE: Final = (
    "no reconcile schedule: items are hidden once their permission evidence is older than {window}"
)
LONG_GAP: Final = (
    "the longest gap of the reconcile schedule is {gap}, over the permission freshness window of "
    "{window}: items are hidden in between"
)


def _seconds(value: timedelta) -> str:
    return f"{int(value.total_seconds())} seconds"


def _freshness_warnings(definition: Definition, settings: Settings) -> tuple[str, ...]:
    """The scheduler's own rule (M02-9): a warning, never a refusal."""
    window = freshness_from_settings(settings).window(definition.connector_type)
    if definition.reconcile_schedule is None:
        return (NO_RECONCILE.format(window=_seconds(window)),)
    gap = longest_gap(definition.reconcile_schedule, datetime.now(UTC))
    if gap <= window:
        return ()
    return (LONG_GAP.format(gap=_seconds(gap), window=_seconds(window)),)


def _check_schedule(value: str | None, name: str) -> None:
    if value is None:
        return
    try:
        parse(value)
    except InvalidCron:
        raise Refused(
            INVALID, f"`{name}` is not a valid five-field cron expression", field=name
        ) from None


def validate(definition: Definition, settings: Settings, types: Collection[str]) -> tuple[str, ...]:
    """Everything that needs no database: the warnings, or :class:`Refused`."""
    check_shape(definition)
    if definition.connector_type not in types:
        raise Refused(
            INVALID, "`connector_type` is not a registered connector type", field="connector_type"
        )
    _check_schedule(definition.schedule, "schedule")
    _check_schedule(definition.reconcile_schedule, "reconcile_schedule")
    where = onboard_calc.credential_address(definition.config)
    if where is not None:
        text = onboard_calc.ADDRESS_TEXT.format(where=where)
        raise Refused(INVALID, text, field=onboard_calc.ROOT)
    for name, paths in onboard_calc.key_paths(definition.config).items():
        named = settings.embeddings_credential_ref
        refusal = onboard_calc.platform_refusal(name, paths[0], named)
        if refusal is not None:
            raise Refused(INVALID, refusal, field=onboard_calc.ROOT)
    return _freshness_warnings(definition, settings)
